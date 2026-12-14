"""Tests for swappable routing adapters, A* Dijkstra oracle, and bounds."""

import heapq
import itertools
import math
from pathlib import Path

import pytest

from pycodevis import fonts, layout, measure, model, routing, themes
from pycodevis.routing import _geometry, _orthogonal

FIXTURES = Path(__file__).parent / "fixtures"


def _dijkstra_oracle(
    nodes: tuple[measure.Point, ...],
    adj: dict[int, list[tuple[int, float, int]]],
    start_idx: int,
    goal_idx: int,
    bend_penalty: float,
) -> float | None:
    """Reference Dijkstra shortest-path cost over (node, incoming_dir)."""
    start_state = (start_idx, -1)
    dist: dict[tuple[int, int], float] = {start_state: 0.0}
    counter = itertools.count()
    pq: list[tuple[float, int, tuple[int, int]]] = [
        (0.0, next(counter), start_state)
    ]
    while pq:
        d, _tie, state = heapq.heappop(pq)
        if d > dist.get(state, math.inf) + 1e-12:
            continue
        u, prev_dir = state
        if u == goal_idx:
            return d
        for v, length, edge_dir in adj.get(u, ()):
            turn = (
                bend_penalty if prev_dir != -1 and prev_dir != edge_dir else 0.0
            )
            cand = d + length + turn
            nxt = (v, edge_dir)
            if cand < dist.get(nxt, math.inf):
                dist[nxt] = cand
                heapq.heappush(pq, (cand, next(counter), nxt))
    return None


def _path_cost(pts: tuple[measure.Point, ...], bend_penalty: float) -> float:
    total = 0.0
    prev_dir: int | None = None
    for a, b in itertools.pairwise(pts):
        dx = b.x - a.x
        dy = b.y - a.y
        total += abs(dx) + abs(dy)
        cur_dir = (
            (0 if dx > 0 else 1) if abs(dx) >= abs(dy) else (2 if dy > 0 else 3)
        )
        if prev_dir is not None and cur_dir != prev_dir:
            total += bend_penalty
        prev_dir = cur_dir
    return total


def test_router_registry_lists_both_builtins() -> None:
    """Both orthogonal and curved routers are registered by default."""
    assert routing.list_routers() == ("curved", "orthogonal")
    assert routing.get_router("orthogonal").name == "orthogonal"
    assert routing.get_router("curved").name == "curved"


def test_astar_matches_dijkstra_oracle_on_obstacle_maze() -> None:
    """Visibility-graph A* finds exact optimal bend-penalized cost."""
    obstacles = (
        measure.Rect(80.0, 20.0, 60.0, 120.0),
        measure.Rect(180.0, 60.0, 60.0, 120.0),
        measure.Rect(120.0, 160.0, 90.0, 40.0),
    )
    diag_bounds = measure.Rect(0.0, 0.0, 300.0, 240.0)
    start = measure.Point(20.0, 75.0)
    goal = measure.Point(275.0, 110.0)

    nodes, adj, s_idx, g_idx = _orthogonal.build_visibility_graph(
        start, goal, obstacles, diagram_bounds=diag_bounds
    )
    astar_path = _orthogonal.solve_orthogonal_astar(
        nodes, adj, s_idx, g_idx, bend_penalty=_orthogonal.BEND_PENALTY
    )
    oracle_cost = _dijkstra_oracle(
        nodes, adj, s_idx, g_idx, bend_penalty=_orthogonal.BEND_PENALTY
    )
    assert astar_path is not None
    assert oracle_cost is not None
    assert _path_cost(astar_path, _orthogonal.BEND_PENALTY) == pytest.approx(
        oracle_cost, abs=1e-6
    )
    # Every segment stays clear of every obstacle interior.
    for a, b in itertools.pairwise(astar_path):
        for obs in obstacles:
            assert not _geometry.segment_intersects_rect(a, b, obs)


def test_cubic_bounds_captures_interior_extrema() -> None:
    """cubic_bounds solves B'(t)=0 and captures overshoot past endpoints."""
    seg = routing.CubicSegment(
        p0=measure.Point(0.0, 0.0),
        p1=measure.Point(100.0, -120.0),
        p2=measure.Point(100.0, 120.0),
        p3=measure.Point(20.0, 0.0),
    )
    bounds = _geometry.cubic_bounds(seg)
    samples = [_geometry.eval_cubic(seg, i / 200.0) for i in range(201)]
    sample_max_x = max(p.x for p in samples)
    sample_min_y = min(p.y for p in samples)
    sample_max_y = max(p.y for p in samples)
    assert bounds.right >= sample_max_x - 1e-4
    assert bounds.top <= sample_min_y + 1e-4
    assert bounds.bottom >= sample_max_y - 1e-4
    # Must exceed endpoints (x=20, y=0).
    assert bounds.right > 50.0
    assert bounds.top < -20.0
    assert bounds.bottom > 20.0


@pytest.mark.parametrize("layout_name", ["row-packing", "layered"])
@pytest.mark.parametrize("router_name", ["orthogonal", "curved"])
@pytest.mark.parametrize(
    "fixture_name",
    ["modern_person_087ff44.json", "modern_complex_087ff44.json"],
)
def test_routing_matrix_and_union_bounds(
    layout_name: str, router_name: str, fixture_name: str
) -> None:
    """All layout x router combinations route every connector with valid bounds."""
    trace = model.parse_modern_trace(
        (FIXTURES / fixture_name).read_text(encoding="utf-8")
    )
    opts = model.ModelOptions()
    steps = tuple(model.prepare_step(s, opts) for s in trace.steps)
    measured = measure.measure_steps(
        steps,
        measure.MeasureOptions(),
        themes.default_typography(),
        fonts.default_font_engine(),
    )
    lay = layout.get_layout(layout_name)
    rtr = routing.get_router(router_name)

    routed_all: list[routing.RoutedDiagram] = []
    prev: layout.LaidOutDiagram | None = None
    for diag in measured:
        laid = lay.layout(diag, previous=prev)
        routed = rtr.route(laid)
        routed_all.append(routed)
        prev = laid
        assert len(routed.edges) == len(diag.connectors)

        bmap = laid.box_map()
        for edge in routed.edges:
            assert edge.path_d.startswith("M ")
            target_body = bmap[edge.target_id].body_bounds
            tip = edge.arrowhead.tip
            # Arrowhead tip rests on target inner body boundary.
            on_vertical = (
                abs(tip.x - target_body.left) < 1e-4
                or abs(tip.x - target_body.right) < 1e-4
            ) and (target_body.top - 1e-4 <= tip.y <= target_body.bottom + 1e-4)
            on_horizontal = (
                abs(tip.y - target_body.top) < 1e-4
                or abs(tip.y - target_body.bottom) < 1e-4
            ) and (target_body.left - 1e-4 <= tip.x <= target_body.right + 1e-4)
            assert on_vertical or on_horizontal

            # For orthogonal edges, verify interior segments after exit stub
            # never cross unrelated box interiors.
            if router_name == "orthogonal" and len(edge.polyline) >= 4:
                mid_segs = list(itertools.pairwise(edge.polyline[1:-1]))
                for a, b in mid_segs:
                    for pb in laid.all_boxes():
                        assert not _geometry.segment_intersects_rect(
                            a, b, pb.bounds, eps=0.5
                        )

    union = routing.compute_union_bounds(routed_all, padding=4.0)
    for routed in routed_all:
        for pb in routed.laid_out.all_boxes():
            assert union.left <= pb.bounds.left + 1e-6
            assert union.top <= pb.bounds.top + 1e-6
            assert union.right >= pb.bounds.right - 1e-6
            assert union.bottom >= pb.bounds.bottom - 1e-6
        for edge in routed.edges:
            assert union.left <= edge.bounds.left + 1e-6
            assert union.top <= edge.bounds.top + 1e-6
            assert union.right >= edge.bounds.right - 1e-6
            assert union.bottom >= edge.bounds.bottom - 1e-6


def test_text_memory_labels_emits_zero_routed_edges() -> None:
    """When text_memory_labels=True, routers receive and emit zero edges."""
    trace = model.parse_modern_trace(
        (FIXTURES / "modern_complex_087ff44.json").read_text(encoding="utf-8")
    )
    step = model.prepare_step(trace.steps[-1], model.ModelOptions())
    diag = measure.measure_steps(
        [step],
        measure.MeasureOptions(text_memory_labels=True),
        themes.default_typography(),
        fonts.default_font_engine(),
    )[0]
    laid = layout.RowPackingLayout().layout(diag)
    for rtr in (routing.OrthogonalRouter(), routing.CurvedRouter()):
        routed = rtr.route(laid)
        assert routed.edges == ()


def test_self_loop_and_exterior_fallback_lanes_separate() -> None:
    """Self-loops and indexed fallback lanes stay distinct and non-overlapping."""
    raw = {
        "mainClass": "SelfLoop",
        "code": "class SelfLoop {}",
        "steps": [
            {
                "line": 5,
                "method": "main",
                "class": "SelfLoop",
                "callStack": [
                    {
                        "method": "main",
                        "class": "SelfLoop",
                        "line": 5,
                        "callId": 1,
                        "locals": [
                            {"name": "n", "type": "Node", "value": {"ref": 1}}
                        ],
                    }
                ],
                "heap": {
                    "1": {
                        "id": 1,
                        "kind": "object",
                        "type": "Node",
                        "fields": [
                            {"name": "a", "type": "Node", "value": {"ref": 1}},
                            {"name": "b", "type": "Node", "value": {"ref": 1}},
                        ],
                    }
                },
            }
        ],
    }
    trace = model.parse_modern_trace(raw)
    step = model.prepare_step(trace.steps[0], model.ModelOptions())
    diag = measure.measure_steps(
        [step],
        measure.MeasureOptions(),
        themes.default_typography(),
        fonts.default_font_engine(),
    )[0]
    laid = layout.RowPackingLayout().layout(diag)
    for rtr in (routing.OrthogonalRouter(), routing.CurvedRouter()):
        routed = rtr.route(laid)
        assert len(routed.edges) == 3

    # Verify exterior fallback lane spacing directly.
    b = measure.Rect(0.0, 0.0, 200.0, 100.0)
    lane0 = _orthogonal._exterior_lane_fallback(
        measure.Point(100.0, 20.0), measure.Point(20.0, 80.0), b, 0
    )
    lane1 = _orthogonal._exterior_lane_fallback(
        measure.Point(100.0, 40.0), measure.Point(20.0, 90.0), b, 1
    )
    bottom0 = max(p.y for p in lane0)
    bottom1 = max(p.y for p in lane1)
    assert bottom1 - bottom0 >= _geometry.SHAFT_CLEARANCE
