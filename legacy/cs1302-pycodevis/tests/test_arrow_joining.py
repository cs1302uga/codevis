"""Failure-mode and invariant tests for same-side arrow joining."""

import itertools
import json
import math
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest

import pycodevis
from pycodevis import cli, fonts, layout, measure, model, routing, svg, themes
from pycodevis.routing import _curved, _geometry

SVG_NS = "http://www.w3.org/2000/svg"


def _laid_out(
    raw: dict[str, Any],
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    trace = model.parse_modern_trace(raw)
    step = model.prepare_step(trace.steps[0], model.ModelOptions())
    measured = measure.measure_steps(
        (step,),
        measure.MeasureOptions(),
        themes.default_typography(),
        fonts.default_font_engine(),
    )[0]
    return layout.get_layout(layout_name).layout(measured)


def _alias2_raw() -> dict[str, Any]:
    return {
        "mainClass": "Alias2",
        "code": "public class Alias2 {}",
        "steps": [
            {
                "line": 6,
                "method": "main",
                "class": "Alias2",
                "callStack": [
                    {
                        "method": "main",
                        "class": "Alias2",
                        "line": 6,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "p1",
                                "type": "Person",
                                "value": {"ref": 10},
                            },
                            {
                                "name": "p2",
                                "type": "Person",
                                "value": {"ref": 10},
                            },
                            {
                                "name": "other",
                                "type": "String",
                                "value": {"ref": 11},
                            },
                        ],
                    }
                ],
                "heap": {
                    "10": {
                        "id": 10,
                        "kind": "object",
                        "type": "Person",
                        "fields": [
                            {
                                "name": "name",
                                "type": "String",
                                "value": {"ref": 11},
                            },
                            {"name": "age", "type": "int", "value": 21},
                        ],
                    },
                    "11": {
                        "id": 11,
                        "kind": "string",
                        "type": "String",
                        "value": "Ada",
                    },
                },
            }
        ],
    }


def _fanin4_raw() -> dict[str, Any]:
    return {
        "mainClass": "FanIn4",
        "code": "public class FanIn4 {}",
        "steps": [
            {
                "line": 12,
                "method": "main",
                "class": "FanIn4",
                "callStack": [
                    {
                        "method": "main",
                        "class": "FanIn4",
                        "line": 12,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "first",
                                "type": "Node",
                                "value": {"ref": 20},
                            },
                            {
                                "name": "second",
                                "type": "Node",
                                "value": {"ref": 20},
                            },
                            {
                                "name": "third",
                                "type": "Node",
                                "value": {"ref": 20},
                            },
                            {
                                "name": "holder",
                                "type": "Box",
                                "value": {"ref": 21},
                            },
                        ],
                    }
                ],
                "heap": {
                    "20": {
                        "id": 20,
                        "kind": "object",
                        "type": "Node",
                        "fields": [{"name": "val", "type": "int", "value": 99}],
                    },
                    "21": {
                        "id": 21,
                        "kind": "object",
                        "type": "Box",
                        "fields": [
                            {
                                "name": "target",
                                "type": "Node",
                                "value": {"ref": 20},
                            }
                        ],
                    },
                },
            }
        ],
    }


def _mixed_active_raw() -> dict[str, Any]:
    return {
        "mainClass": "MixedFrames",
        "code": "public class MixedFrames {}",
        "steps": [
            {
                "line": 14,
                "method": "helper",
                "class": "MixedFrames",
                "statics": [
                    {
                        "name": "MixedFrames.SHARED",
                        "type": "Item",
                        "value": {"ref": 30},
                    }
                ],
                "callStack": [
                    {
                        "method": "main",
                        "class": "MixedFrames",
                        "line": 5,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "orig",
                                "type": "Item",
                                "value": {"ref": 30},
                            },
                            {
                                "name": "tag",
                                "type": "String",
                                "value": {"ref": 31},
                            },
                        ],
                    },
                    {
                        "method": "helper",
                        "class": "MixedFrames",
                        "line": 14,
                        "callId": 2,
                        "locals": [
                            {
                                "name": "param",
                                "type": "Item",
                                "value": {"ref": 30},
                            },
                            {
                                "name": "alias",
                                "type": "Item",
                                "value": {"ref": 30},
                            },
                        ],
                    },
                ],
                "heap": {
                    "30": {
                        "id": 30,
                        "kind": "object",
                        "type": "Item",
                        "fields": [
                            {"name": "id", "type": "int", "value": 7},
                            {
                                "name": "label",
                                "type": "String",
                                "value": {"ref": 31},
                            },
                        ],
                    },
                    "31": {
                        "id": 31,
                        "kind": "string",
                        "type": "String",
                        "value": "shared",
                    },
                },
            }
        ],
    }


def _cycle_multi_raw() -> dict[str, Any]:
    return {
        "mainClass": "CycleMulti",
        "code": "public class CycleMulti {}",
        "steps": [
            {
                "line": 18,
                "method": "main",
                "class": "CycleMulti",
                "callStack": [
                    {
                        "method": "main",
                        "class": "CycleMulti",
                        "line": 18,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "head",
                                "type": "Node",
                                "value": {"ref": 40},
                            },
                            {
                                "name": "curr",
                                "type": "Node",
                                "value": {"ref": 40},
                            },
                            {
                                "name": "tail",
                                "type": "Node",
                                "value": {"ref": 41},
                            },
                        ],
                    }
                ],
                "heap": {
                    "40": {
                        "id": 40,
                        "kind": "object",
                        "type": "Node",
                        "fields": [
                            {"name": "val", "type": "int", "value": 1},
                            {
                                "name": "next",
                                "type": "Node",
                                "value": {"ref": 41},
                            },
                            {
                                "name": "selfRef",
                                "type": "Node",
                                "value": {"ref": 40},
                            },
                        ],
                    },
                    "41": {
                        "id": 41,
                        "kind": "object",
                        "type": "Node",
                        "fields": [
                            {"name": "val", "type": "int", "value": 2},
                            {
                                "name": "prev",
                                "type": "Node",
                                "value": {"ref": 40},
                            },
                        ],
                    },
                },
            }
        ],
    }


def _assert_ir_and_svg_invariants(routed: routing.RoutedDiagram) -> ET.Element:
    """Assert universal IR, union-bounds, and 4-pass SVG invariants."""
    assert len(routed.edges) == len(routed.laid_out.measured.connectors)
    edge_by_id = {e.port_id: e for e in routed.edges}

    for trunk in routed.trunks:
        assert len(trunk.edge_ids) >= 2
        for eid in trunk.edge_ids:
            assert edge_by_id[eid].is_active == trunk.is_active

    union = routing.compute_union_bounds((routed,), padding=4.0)
    for edge in routed.edges:
        assert union.left <= edge.bounds.left + 1e-6
        assert union.top <= edge.bounds.top + 1e-6
        assert union.right >= edge.bounds.right - 1e-6
        assert union.bottom >= edge.bounds.bottom - 1e-6
    for trunk in routed.trunks:
        assert union.left <= trunk.bounds.left + 1e-6
        assert union.top <= trunk.bounds.top + 1e-6
        assert union.right >= trunk.bounds.right - 1e-6
        assert union.bottom >= trunk.bounds.bottom - 1e-6

    doc = svg.render_svg(routed, theme=themes.DEFAULT_THEME)
    root = ET.fromstring(doc)
    conn_layer = next(
        el
        for el in root.iter(f"{{{SVG_NS}}}g")
        if el.attrib.get("data-layer") == "connectors"
    )
    expected_heads = sum(
        1 for t in routed.trunks if t.arrowhead is not None
    ) + sum(1 for e in routed.edges if e.trunk_id is None)
    rendered_heads = list(conn_layer.iter(f"{{{SVG_NS}}}polygon"))
    assert len(rendered_heads) == expected_heads

    # Verify pointer-events="none" on every connector shape and 4-pass order
    # (every inactive connector group precedes every active connector group).
    seen_active = False
    for grp in list(conn_layer):
        for shape in grp:
            assert shape.attrib.get("pointer-events") == "none"
        fills = [
            v
            for el in grp
            for v in (el.attrib.get("fill", ""), el.attrib.get("stroke", ""))
        ]
        is_grp_active = any("var(--codevis-arrow)" in f for f in fills)
        is_grp_inactive = any(
            "var(--codevis-inactiveArrow)" in f for f in fills
        )
        assert is_grp_active != is_grp_inactive
        if is_grp_active:
            seen_active = True
        else:
            assert not seen_active, "Inactive connector emitted after active!"

    return root


@pytest.mark.parametrize("layout_name", ["row-packing", "layered"])
@pytest.mark.parametrize(
    "router_cls", [routing.OrthogonalRouter, routing.CurvedRouter]
)
def test_mixed_active_inactive_splits_trunks_and_staggers_buses(
    layout_name: str,
    router_cls: type[routing.OrthogonalRouter | routing.CurvedRouter],
) -> None:
    """Active and inactive arrows never mix; orthogonal buses stagger bus_x."""
    laid = _laid_out(_mixed_active_raw(), layout_name=layout_name)
    routed = router_cls().route(laid)
    root = _assert_ir_and_svg_invariants(routed)

    item_trunks = [
        t
        for t in routed.trunks
        if t.target_id == "heap:30" and t.arrowhead is not None
    ]
    assert len(item_trunks) == 2
    assert {t.is_active for t in item_trunks} == {False, True}

    if router_cls is routing.OrthogonalRouter:
        xs = [t.join_point.x for t in item_trunks]
        assert abs(xs[0] - xs[1]) >= _geometry.SHAFT_CLEARANCE

    # Both gray and blue arrowheads are emitted in the SVG.
    conn_layer = next(
        el
        for el in root.iter(f"{{{SVG_NS}}}g")
        if el.attrib.get("data-layer") == "connectors"
    )
    head_fills = {
        el.attrib["fill"] for el in conn_layer.iter(f"{{{SVG_NS}}}polygon")
    }
    assert head_fills == {
        "var(--codevis-arrow)",
        "var(--codevis-inactiveArrow)",
    }


@pytest.mark.parametrize("layout_name", ["row-packing", "layered"])
@pytest.mark.parametrize(
    "router_cls", [routing.OrthogonalRouter, routing.CurvedRouter]
)
def test_cycle_multi_zero_box_hits_and_shared_corridor_invariants(
    layout_name: str,
    router_cls: type[routing.OrthogonalRouter | routing.CurvedRouter],
) -> None:
    """Cycle + self-loop scenario avoids boxes and merges shared corridors."""
    laid = _laid_out(_cycle_multi_raw(), layout_name=layout_name)
    routed = router_cls().route(laid)
    _assert_ir_and_svg_invariants(routed)

    # Curved layered: selfRef + prev merge into one upstream sweep trunk with
    # zero different-target crossings against Node@40.next!
    if router_cls is routing.CurvedRouter and layout_name == "layered":
        sweep_trunks = [t for t in routed.trunks if t.arrowhead is None]
        assert len(sweep_trunks) == 1
        assert sweep_trunks[0].target_id == "heap:40"

        # Check zero crossings between Node@40.next and the merged heap:40 sweep.
        next_edge = next(e for e in routed.edges if e.port_id.endswith(":next"))
        next_segs = _curved._sample_sweep_segments(
            next_edge.curves,
            (next_edge.polyline[2], next_edge.polyline[3]),
        )
        merged_curves = list(sweep_trunks[0].curves)
        for eid in sweep_trunks[0].edge_ids:
            merged_curves.extend(
                next(e for e in routed.edges if e.port_id == eid).curves
            )
        merged_segs = _curved._sample_sweep_segments(
            merged_curves,
            (sweep_trunks[0].polyline[0], sweep_trunks[0].polyline[1]),
        )
        for a1, a2 in next_segs:
            for b1, b2 in merged_segs:
                assert (
                    _geometry.segment_to_segment_distance(a1, a2, b1, b2) > 1e-3
                )

    # Orthogonal: selfRef + prev share a bottom merge trunk on heap:40.
    if router_cls is routing.OrthogonalRouter:
        bot_trunks = [
            t
            for t in routed.trunks
            if t.target_id == "heap:40" and ":bottom:" in t.id
        ]
        assert len(bot_trunks) == 1


def test_standalone_self_loop_stays_local_and_unjoined() -> None:
    """A self-loop without a sibling sweep stays unjoined in CurvedRouter."""
    raw = {
        "mainClass": "SoloSelf",
        "code": "public class SoloSelf {}",
        "steps": [
            {
                "line": 5,
                "method": "main",
                "class": "SoloSelf",
                "callStack": [
                    {
                        "method": "main",
                        "class": "SoloSelf",
                        "line": 5,
                        "callId": 1,
                        "locals": [
                            {"name": "a", "type": "Node", "value": {"ref": 1}},
                            {"name": "b", "type": "Node", "value": {"ref": 1}},
                        ],
                    }
                ],
                "heap": {
                    "1": {
                        "id": 1,
                        "kind": "object",
                        "type": "Node",
                        "fields": [
                            {"name": "me", "type": "Node", "value": {"ref": 1}}
                        ],
                    }
                },
            }
        ],
    }
    laid = _laid_out(raw, layout_name="layered")
    routed = routing.CurvedRouter().route(laid)
    _assert_ir_and_svg_invariants(routed)

    self_edge = next(e for e in routed.edges if e.port_id.endswith(":me"))
    assert self_edge.trunk_id is None


def test_alias2_orthogonal_snaps_primary_to_zero_bends() -> None:
    """In orthogonal alias2, aligned p1 is a 0-bend straight line into trunk."""
    laid = _laid_out(_alias2_raw(), layout_name="row-packing")
    routed = routing.OrthogonalRouter().route(laid)
    _assert_ir_and_svg_invariants(routed)

    p1 = next(e for e in routed.edges if e.port_id.endswith(":p1"))
    p2 = next(e for e in routed.edges if e.port_id.endswith(":p2"))
    assert p1.trunk_id is not None
    assert p1.trunk_id == p2.trunk_id
    # p1 is strictly horizontal (all vertices share p1.dot.y).
    assert all(abs(pt.y - p1.dot.y) < 1e-6 for pt in p1.polyline)
    person_trunks = [t for t in routed.trunks if t.target_id == "heap:10"]
    assert len(person_trunks) == 1


def test_fanin4_multiside_and_curved_upward_gap_sweep() -> None:
    """fanin4 centers bottom singleton in orthogonal & sweeps UP in curved."""
    laid_rp = _laid_out(_fanin4_raw(), layout_name="row-packing")
    routed_ortho = routing.OrthogonalRouter().route(laid_rp)
    _assert_ir_and_svg_invariants(routed_ortho)

    left_trunks = [t for t in routed_ortho.trunks if t.target_id == "heap:20"]
    assert len(left_trunks) == 1
    assert len(left_trunks[0].edge_ids) == 3
    box_edge = next(
        e for e in routed_ortho.edges if e.port_id.endswith(":target")
    )
    assert box_edge.trunk_id is None
    node20_body = laid_rp.box_map()["heap:20"].body_bounds
    assert box_edge.arrowhead.tip.x == pytest.approx(node20_body.cx, abs=1e-4)

    laid_ly = _laid_out(_fanin4_raw(), layout_name="layered")
    routed_curved = routing.CurvedRouter().route(laid_ly)
    _assert_ir_and_svg_invariants(routed_curved)
    box_edge_c = next(
        e for e in routed_curved.edges if e.port_id.endswith(":target")
    )
    box21 = laid_ly.box_map()["heap:21"].bounds
    # Curved Box@21.target routes UP through the gap above Box@21 (never below!).
    assert box_edge_c.bounds.bottom <= box21.bottom + 4.0


def test_obstacle_blocking_merge_bus_falls_back_cleanly() -> None:
    """An intervening box blocking bus_x forces clean fallback with 0 hits."""
    laid = _laid_out(_alias2_raw(), layout_name="row-packing")
    bmap = laid.box_map()
    target = bmap["heap:10"]
    # Inject a synthetic obstacle box right across bus_x between p1 and p2!
    blocker_box = measure.MeasuredBox(
        id="heap:999",
        kind="heap",
        width=28.0,
        height=18.0,
        body_rect=measure.Rect(0.0, 0.0, 28.0, 18.0),
        shapes=(
            measure.BoxRect(
                rect=measure.Rect(0.0, 0.0, 28.0, 18.0),
                fill_role="object",
                stroke_role="border",
            ),
        ),
        texts=(),
        local_arrows=(),
        ports=(),
        is_active=True,
        struct_signature=("blocker",),
    )
    blocker = layout.PlacedBox(
        box=blocker_box,
        x=target.body_bounds.left - 30.0,
        y=target.body_bounds.top + 28.0,
    )
    crowded = layout.LaidOutDiagram(
        measured=laid.measured,
        stack_boxes=laid.stack_boxes,
        heap_boxes=(*laid.heap_boxes, blocker),
        heap_rows=laid.heap_rows,
    )
    routed = routing.OrthogonalRouter().route(crowded)
    _assert_ir_and_svg_invariants(routed)
    for edge in routed.edges:
        if len(edge.polyline) >= 4:
            for a, b in itertools.pairwise(edge.polyline[1:-1]):
                assert not _geometry.segment_intersects_rect(
                    a, b, blocker.bounds, eps=0.5
                )


def test_narrow_corridor_and_tiny_target_box_dissolve_safely() -> None:
    """Narrow (<20 px) gutter and tiny (<=16 px) target box produce finite SVGs."""
    laid = _laid_out(_mixed_active_raw(), layout_name="row-packing")
    # Compress heap boxes right up to 14 px from the stack column and shrink
    # heap:30's body height to 12 px to stress both narrow-corridor & tiny-box paths.
    stack_right = max(b.bounds.right for b in laid.stack_boxes)
    shifted_heap: list[layout.PlacedBox] = []
    for pb in laid.heap_boxes:
        if pb.box.id == "heap:30":
            tiny_body = measure.Rect(
                pb.box.body_rect.x,
                pb.box.body_rect.y,
                pb.box.body_rect.width,
                12.0,
            )
            tiny_box = measure.MeasuredBox(
                id=pb.box.id,
                kind=pb.box.kind,
                width=pb.box.width,
                height=tiny_body.bottom,
                body_rect=tiny_body,
                shapes=pb.box.shapes,
                texts=pb.box.texts,
                local_arrows=pb.box.local_arrows,
                ports=pb.box.ports,
                is_active=pb.box.is_active,
                struct_signature=pb.box.struct_signature,
            )
            shifted_heap.append(
                layout.PlacedBox(box=tiny_box, x=stack_right + 14.0, y=pb.y)
            )
        else:
            shifted_heap.append(
                layout.PlacedBox(box=pb.box, x=pb.x - 36.0, y=pb.y)
            )
    tight = layout.LaidOutDiagram(
        measured=laid.measured,
        stack_boxes=laid.stack_boxes,
        heap_boxes=tuple(shifted_heap),
        heap_rows=laid.heap_rows,
    )

    for router in (routing.OrthogonalRouter(), routing.CurvedRouter()):
        routed = router.route(tight)
        _assert_ir_and_svg_invariants(routed)
        for edge in routed.edges:
            assert math.isfinite(edge.bounds.x)
            assert math.isfinite(edge.bounds.y)
            assert math.isfinite(edge.bounds.width)
            assert math.isfinite(edge.bounds.height)
            # Zero trunks may ever mix active & inactive.
        for trunk in routed.trunks:
            assert all(
                e.is_active == trunk.is_active
                for e in routed.edges
                if e.port_id in trunk.edge_ids
            )


@pytest.mark.parametrize("router_name", ["orthogonal", "curved"])
def test_join_arrows_false_and_cli_flag_disable_trunks(
    router_name: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """join_arrows=False and --no-join-arrows produce zero trunks and 1 head/edge."""
    assert hasattr(pycodevis, "SharedTrunk")
    laid = _laid_out(_fanin4_raw(), layout_name="row-packing")
    rtr: routing.RoutingAlgorithm = (
        routing.OrthogonalRouter(join_arrows=False)
        if router_name == "orthogonal"
        else routing.CurvedRouter(join_arrows=False)
    )
    routed = rtr.route(laid)
    assert routed.trunks == ()
    assert all(e.trunk_id is None for e in routed.edges)
    _assert_ir_and_svg_invariants(routed)

    # Verify CLI --no-join-arrows emits zero data-trunk-id groups.
    trace_file = tmp_path / "fanin4.json"
    trace_file.write_text(json.dumps(_fanin4_raw()), encoding="utf-8")
    rc = cli.main([
        "render",
        str(trace_file),
        "--router",
        router_name,
        "--no-join-arrows",
    ])
    assert rc == 0
    root = ET.fromstring(capsys.readouterr().out)
    trunk_groups = [
        el for el in root.iter(f"{{{SVG_NS}}}g") if "data-trunk-id" in el.attrib
    ]
    assert trunk_groups == []
