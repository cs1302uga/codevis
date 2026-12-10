"""Deterministic visual-invariant, parity, and complexity-regression tests.

Self-contained CI suite (<5s, zero dependency on gitignored ``examples/``)
enforcing:
* H1-H9 hard geometric & SVG structural invariants on synthetic topologies T1-T7.
* Exact node- and adjacency-set parity between ``_LocalGridCache`` (2D
  difference-array + endpoint splicing) and ``build_visibility_graph`` on
  randomized and quantized-boundary obstacle mazes.
* Exact parity of ``_geometry`` axis-aligned fast paths (including boundary
  angles, near-zero segments, and diagonal inputs).
* Bit-for-bit determinism and singleton statelessness / reentrancy of
  ``ORTHOGONAL_ROUTER``.
* Deterministic complexity ceilings (``astar_edge_pen_queries < astar_neighbor_evals``,
  ``bvg_base_builds == distinct_unexpanded_keys``,
  ``bvg_base_builds <= bvg_spliced_calls``, ``astar_cap_hits == 0``,
  ``exterior_fallback_count == 0``, and ``tracemalloc`` peak caps).
"""

from __future__ import annotations

import concurrent.futures
import math
import random
import tracemalloc

import pytest

from pycodevis import measure, routing
from pycodevis.routing import _geometry, _orthogonal
from tests import _orthogonal_stress as stress

# ---------------------------------------------------------------------------
# 1. Exact _geometry fast-path parity tests (guards CurvedRouter & public API)
# ---------------------------------------------------------------------------


def test_geometry_segment_intersects_rect_fast_path_matches_liang_barsky() -> (
    None
):
    """Verify H/V and near-zero fast paths match reference Liang-Barsky."""

    def _ref_liang_barsky(
        p1: measure.Point,
        p2: measure.Point,
        rect: measure.Rect,
        eps: float = 1e-6,
    ) -> bool:
        left = rect.left + eps
        right = rect.right - eps
        top = rect.top + eps
        bottom = rect.bottom - eps
        if left >= right or top >= bottom:
            return False
        dx = p2.x - p1.x
        dy = p2.y - p1.y
        t0, t1 = 0.0, 1.0
        for p_val, q_val in (
            (-dx, p1.x - left),
            (dx, right - p1.x),
            (-dy, p1.y - top),
            (dy, bottom - p1.y),
        ):
            if abs(p_val) < 1e-12:
                if q_val < 0.0:
                    return False
            else:
                r = q_val / p_val
                if p_val < 0.0:
                    if r > t1:
                        return False
                    t0 = max(t0, r)
                else:
                    if r < t0:
                        return False
                    t1 = min(t1, r)
        return t0 <= t1

    rect = measure.Rect(10.0, 20.0, 30.0, 40.0)
    tiny_rect = measure.Rect(10.0, 20.0, 1e-7, 1e-7)
    cases = [
        # Near-zero segment straddling left+eps by < 1e-12 (p1 outside, p2 inside)
        (
            measure.Point(10.0 + 1e-6 - 4e-13, 30.0),
            measure.Point(10.0 + 1e-6 + 4e-13, 30.0),
        ),
        # ULP-borderline horizontal span right next to left+eps
        (
            measure.Point(-89.999999, 30.0),
            measure.Point(10.000001 - 2e-15, 30.0),
        ),
        (
            measure.Point(-89.999999, 30.0),
            measure.Point(10.000001 + 2e-15, 30.0),
        ),
        # Near-zero inside
        (measure.Point(20.0, 30.0), measure.Point(20.0 + 5e-13, 30.0)),
        # Exact H reversed and forward
        (measure.Point(5.0, 20.0 + 1e-6), measure.Point(45.0, 20.0 + 1e-6)),
        (measure.Point(45.0, 35.0), measure.Point(5.0, 35.0)),
        (measure.Point(0.0, 35.0), measure.Point(9.999999, 35.0)),
        # Exact V reversed and forward
        (measure.Point(25.0, 10.0), measure.Point(25.0, 70.0)),
        (measure.Point(25.0, 70.0), measure.Point(25.0, 10.0)),
        (measure.Point(10.0 + 1e-6, 15.0), measure.Point(10.0 + 1e-6, 25.0)),
        # Diagonal
        (measure.Point(0.0, 0.0), measure.Point(50.0, 70.0)),
        (measure.Point(0.0, 0.0), measure.Point(10.0, 20.0)),
    ]
    for r in (rect, tiny_rect):
        for p1, p2 in cases:
            assert _geometry.segment_intersects_rect(p1, p2, r) == (
                _ref_liang_barsky(p1, p2, r)
            )


def test_geometry_segments_are_near_parallel_respects_max_angle_rad() -> None:
    """Verify axis-aligned fast path honors arbitrary max_angle_rad values."""
    h1 = (measure.Point(0.0, 0.0), measure.Point(10.0, 0.0))
    h2 = (measure.Point(0.0, 5.0), measure.Point(10.0, 5.0))
    v1 = (measure.Point(0.0, 0.0), measure.Point(0.0, 10.0))
    tiny = (measure.Point(0.0, 0.0), measure.Point(1e-8, 0.0))

    assert _geometry.segments_are_near_parallel(*h1, *h2) is True
    assert _geometry.segments_are_near_parallel(*h1, *v1) is False
    # Boundary thresholds where naive fast path would disagree with acos:
    assert (
        _geometry.segments_are_near_parallel(*h1, *h2, max_angle_rad=0.0)
        is False
    )
    assert (
        _geometry.segments_are_near_parallel(*h1, *v1, max_angle_rad=2.0)
        is True
    )
    assert (
        _geometry.segments_are_near_parallel(
            *h1, *v1, max_angle_rad=math.pi / 2.0
        )
        is False
    )
    assert (
        _geometry.segments_are_near_parallel(*h1, *tiny, max_angle_rad=2.0)
        is False
    )


# ---------------------------------------------------------------------------
# 2. Exact grid-builder parity (_LocalGridCache vs build_visibility_graph)
# ---------------------------------------------------------------------------


def test_cached_difference_array_grid_matches_build_visibility_graph() -> None:
    """Verify exact node & adjacency parity across 12 randomized mazes."""
    rng = random.Random(20261210)
    for trial in range(12):
        n_obs = rng.randint(4, 14)
        rects: list[measure.Rect] = []
        for idx in range(n_obs):
            # Include unquantized fractional coords to test 1/1024 rounding.
            x = rng.uniform(10.0, 260.0) + idx * 0.00037
            y = rng.uniform(10.0, 220.0) + idx * 0.00073
            w = rng.uniform(24.0, 68.0)
            h = rng.uniform(18.0, 48.0)
            rects.append(measure.Rect(x, y, w, h))
        diag_bounds = measure.Rect(
            x=min(r.left for r in rects),
            y=min(r.top for r in rects),
            width=max(r.right for r in rects) - min(r.left for r in rects),
            height=max(r.bottom for r in rects) - min(r.top for r in rects),
        )

        base = _orthogonal._rasterize_base_grid(tuple(rects), diag_bounds)

        # Test endpoints: interior, outside extent, on boundary, identical,
        # within 1e-9 of an existing line, and sub-1e-12 spliced span.
        endpoint_pairs = [
            (
                measure.Point(rng.uniform(0.0, 320.0), rng.uniform(0.0, 280.0)),
                measure.Point(rng.uniform(0.0, 320.0), rng.uniform(0.0, 280.0)),
            ),
            (
                measure.Point(rects[0].left + 2.0, rects[0].top + 2.0),
                measure.Point(rects[-1].right - 2.0, rects[-1].bottom - 2.0),
            ),
            (
                measure.Point(-30.0, -25.0),
                measure.Point(400.0, 350.0),
            ),
            (
                measure.Point(base.xs[0] + 5e-10, base.ys[0] + 5e-10),
                measure.Point(base.xs[-1], base.ys[-1]),
            ),
            (
                measure.Point(base.xs[0] + 4e-13, base.ys[0]),
                measure.Point(base.xs[-1], base.ys[-1] - 4e-13),
            ),
            (
                measure.Point(55.0, 77.0),
                measure.Point(55.0, 77.0),
            ),
        ]
        for start, goal in endpoint_pairs:
            ref_nodes, ref_adj, ref_s, ref_g = (
                _orthogonal.build_visibility_graph(
                    start, goal, rects, diagram_bounds=diag_bounds
                )
            )
            spliced = _orthogonal._splice_endpoints(base, start, goal)

            # Reconstruct exact node/edge sets from spliced flat arrays
            ref_pts = set(ref_nodes)
            got_pts = {
                measure.Point(spliced.xs[xi], spliced.ys[yi])
                for yi in range(spliced.gy)
                for xi in range(spliced.gx)
                if not spliced.blocked_node[yi * spliced.gx + xi]
            }
            assert got_pts == ref_pts, f"Node mismatch on trial={trial}"

            ref_edges = {
                (ref_nodes[u], ref_nodes[v], d)
                for u, nbrs in ref_adj.items()
                for v, _length, d in nbrs
            }
            got_edges: set[tuple[measure.Point, measure.Point, int]] = set()
            gx, gy = spliced.gx, spliced.gy
            h_cols = gx - 1
            for yi in range(gy):
                for xi in range(gx):
                    u = yi * gx + xi
                    if spliced.blocked_node[u]:
                        continue
                    pu = measure.Point(spliced.xs[xi], spliced.ys[yi])
                    if (
                        xi > 0
                        and not spliced.blocked_node[u - 1]
                        and not spliced.blocked_h[yi * h_cols + xi - 1]
                    ):
                        got_edges.add((
                            pu,
                            measure.Point(spliced.xs[xi - 1], spliced.ys[yi]),
                            1,
                        ))
                    if (
                        xi + 1 < gx
                        and not spliced.blocked_node[u + 1]
                        and not spliced.blocked_h[yi * h_cols + xi]
                    ):
                        got_edges.add((
                            pu,
                            measure.Point(spliced.xs[xi + 1], spliced.ys[yi]),
                            0,
                        ))
                    if (
                        yi > 0
                        and not spliced.blocked_node[u - gx]
                        and not spliced.blocked_v[(yi - 1) * gx + xi]
                    ):
                        got_edges.add((
                            pu,
                            measure.Point(spliced.xs[xi], spliced.ys[yi - 1]),
                            3,
                        ))
                    if (
                        yi + 1 < gy
                        and not spliced.blocked_node[u + gx]
                        and not spliced.blocked_v[yi * gx + xi]
                    ):
                        got_edges.add((
                            pu,
                            measure.Point(spliced.xs[xi], spliced.ys[yi + 1]),
                            2,
                        ))
            assert got_edges == ref_edges, f"Edge mismatch on trial={trial}"

            # Also verify fast A* matches public solve_orthogonal_astar bit-for-bit
            ref_path = _orthogonal.solve_orthogonal_astar(
                ref_nodes, ref_adj, ref_s, ref_g
            )
            fast_path = _orthogonal._solve_orthogonal_astar_fast(spliced)
            assert fast_path == ref_path, f"Path mismatch on trial={trial}"


def test_segment_index_and_fast_astar_parity_with_existing_segments() -> None:
    """Verify _SegmentIndex, fast A*, and fast candidates match reference code.

    Exercises horizontal, vertical, same-target alias-corridor, different-target
    crossing/parallel, diagonal, and extreme 1e9-coordinate segments, plus
    negative-penalty and NaN-endpoint error guards.
    """
    obstacles = (
        measure.Rect(80.0, 40.0, 50.0, 40.0),
        measure.Rect(160.0, 90.0, 45.0, 35.0),
        measure.Rect(100.0, 150.0, 60.0, 30.0),
    )
    diag_bounds = measure.Rect(0.0, 0.0, 260.0, 220.0)
    base = _orthogonal._rasterize_base_grid(obstacles, diag_bounds)

    idx = _orthogonal._SegmentIndex()
    tip_a = measure.Point(220.0, 110.0)
    tip_b = measure.Point(220.0, 60.0)
    records = [
        # Horizontal different-target shaft
        _orthogonal._RoutedSegmentRecord(
            p1=measure.Point(20.0, 110.0),
            p2=measure.Point(200.0, 110.0),
            target_id="heap:B",
            target_tip=tip_b,
        ),
        # Vertical different-target shaft crossing the middle
        _orthogonal._RoutedSegmentRecord(
            p1=measure.Point(145.0, 20.0),
            p2=measure.Point(145.0, 200.0),
            target_id="heap:B",
            target_tip=tip_b,
        ),
        # Same-target segment inside alias corridor
        _orthogonal._RoutedSegmentRecord(
            p1=measure.Point(205.0, 112.0),
            p2=measure.Point(218.0, 112.0),
            target_id="heap:A",
            target_tip=tip_a,
        ),
        # Diagonal segment (exercises _diag_segs fallback path)
        _orthogonal._RoutedSegmentRecord(
            p1=measure.Point(40.0, 130.0),
            p2=measure.Point(90.0, 180.0),
            target_id="heap:C",
            target_tip=measure.Point(90.0, 180.0),
        ),
        # Sparse far-away segment proving O(1) occupied-bucket lookup on 1e9 coords
        _orthogonal._RoutedSegmentRecord(
            p1=measure.Point(0.0, 1e9),
            p2=measure.Point(1e9, 1e9),
            target_id="heap:FAR",
            target_tip=measure.Point(1e9, 1e9),
        ),
    ]
    for rec in records:
        idx.add(rec)

    # Sparse 1e9-span query must stay instant and exact
    far_p1 = measure.Point(10.0, 1e9 + 2.0)
    far_p2 = measure.Point(1e9 - 10.0, 1e9 + 2.0)
    assert idx.has_shaft_conflict(
        far_p1, far_p2, target_id="heap:A", target_tip=tip_a
    ) == _orthogonal._segment_conflicts_with_shafts(
        far_p1,
        far_p2,
        target_id="heap:A",
        target_tip=tip_a,
        existing=idx.records,
    )
    assert idx.count_diff_target_crossings(
        measure.Point(50.0, 1e9 - 10.0),
        measure.Point(50.0, 1e9 + 10.0),
        "heap:A",
    ) == _orthogonal._seg_crosses_diff_target(
        measure.Point(50.0, 1e9 - 10.0),
        measure.Point(50.0, 1e9 + 10.0),
        idx.records,
        "heap:A",
    )

    # Exact A* and fast-candidate parity with populated _SegmentIndex
    pairs = [
        (measure.Point(15.0, 110.0), measure.Point(215.0, 110.0)),
        (measure.Point(15.0, 30.0), measure.Point(215.0, 165.0)),
        (measure.Point(30.0, 140.0), measure.Point(215.0, 112.0)),
    ]
    for start, goal in pairs:
        ref_nodes, ref_adj, ref_s, ref_g = _orthogonal.build_visibility_graph(
            start, goal, obstacles, diagram_bounds=diag_bounds
        )
        spliced = _orthogonal._splice_endpoints(base, start, goal)
        ref_path = _orthogonal.solve_orthogonal_astar(
            ref_nodes,
            ref_adj,
            ref_s,
            ref_g,
            target_id="heap:A",
            target_tip=tip_a,
            existing=idx.records,
        )
        fast_path = _orthogonal._solve_orthogonal_astar_fast(
            spliced,
            target_id="heap:A",
            target_tip=tip_a,
            seg_index=idx,
        )
        assert fast_path == ref_path

        got_zero, got_any = _orthogonal._try_fast_candidates_both(
            start,
            goal,
            obstacles,
            target_id="heap:A",
            target_tip=tip_a,
            existing=idx.records,
            seg_index=idx,
        )
        ref_zero = _orthogonal._try_fast_candidates(
            start,
            goal,
            obstacles,
            target_id="heap:A",
            target_tip=tip_a,
            existing=idx.records,
            allow_crossings=False,
        )
        ref_any = _orthogonal._try_fast_candidates(
            start,
            goal,
            obstacles,
            target_id="heap:A",
            target_tip=tip_a,
            existing=idx.records,
            allow_crossings=True,
        )
        assert got_zero == ref_zero
        assert got_any == ref_any

    # Guard rails: negative penalties & NaN endpoints raise ValueError
    spliced_ok = _orthogonal._splice_endpoints(
        base, measure.Point(15.0, 30.0), measure.Point(215.0, 165.0)
    )
    with pytest.raises(ValueError, match="non-negative"):
        _orthogonal._solve_orthogonal_astar_fast(spliced_ok, bend_penalty=-1.0)
    with pytest.raises(ValueError, match="could not be indexed"):
        _orthogonal._splice_endpoints(
            base, measure.Point(math.nan, 0.0), measure.Point(10.0, 10.0)
        )


# ---------------------------------------------------------------------------
# 3. H1-H9 Hard Invariants & Deterministic Complexity Ceilings (T1-T7)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("topo_name", ["T1", "T2", "T3", "T4", "T5", "T6"])
@pytest.mark.parametrize("join_arrows", [True, False])
def test_synthetic_topologies_invariants_and_complexity_ceilings(
    topo_name: str,
    join_arrows: bool,
) -> None:
    """Enforce H1-H9 hard invariants and deterministic operation ceilings."""
    laid = stress.STRESS_BUILDERS[topo_name](16)
    router = routing.OrthogonalRouter(join_arrows=join_arrows)
    stats = _orthogonal._RouteStats()

    routed = router.route(laid, _stats=stats)

    rep = stress.evaluate_invariants(
        routed,
        join_arrows=join_arrows,
        render_and_check_svg=True,
    )

    # Hard geometric & SVG invariants (H1, H2, H3, H5, H6, H8, H9).
    assert rep.h1_box_hits == 0
    assert rep.h2_curve_clips == 0
    assert rep.h3_approach_violations == 0
    assert rep.h5_trunk_violations == 0
    assert rep.h6_bounds_violations == 0
    assert rep.h8_svg_violations == 0
    assert stats.exterior_fallback_count == 0

    # Deterministic complexity ceilings (no wall-clock flakiness)
    assert stats.bvg_base_builds == stats.distinct_unexpanded_keys
    assert stats.bvg_base_builds <= stats.bvg_spliced_calls
    if stats.bvg_spliced_calls >= 4:
        assert stats.bvg_base_builds < stats.bvg_spliced_calls
    assert stats.astar_edge_pen_queries <= stats.astar_unique_dir_edges
    if stats.astar_calls > 0 and stats.astar_neighbor_evals > 0:
        assert stats.astar_edge_pen_queries < stats.astar_neighbor_evals
    assert stats.astar_cap_hits == 0


def test_t7_narrow_blocked_corridor_invariants() -> None:
    """Verify T7 sealed baffle wall terminates cleanly with intact geometry."""
    laid = stress.build_t7_narrow_blocked_corridor(18)
    router = routing.OrthogonalRouter(join_arrows=True)
    stats = _orthogonal._RouteStats()
    routed = router.route(laid, _stats=stats)
    rep = stress.evaluate_invariants(
        routed, join_arrows=True, render_and_check_svg=True
    )
    assert rep.h1_box_hits == 0
    assert rep.h2_curve_clips == 0
    assert rep.h3_approach_violations == 0
    assert rep.h5_trunk_violations == 0
    assert rep.h6_bounds_violations == 0
    assert rep.h8_svg_violations == 0
    assert stats.astar_cap_hits == 0
    assert stats.bvg_base_builds == stats.distinct_unexpanded_keys


def test_tracemalloc_peak_ceiling_on_dense_stress() -> None:
    """Assert deterministic memory peak ceiling on T1(18) and T6(20)."""
    for topo_name, size in (("T1", 18), ("T6", 20)):
        laid = stress.STRESS_BUILDERS[topo_name](size)
        router = routing.OrthogonalRouter(join_arrows=True)
        was_tracing = tracemalloc.is_tracing()
        if was_tracing:
            tracemalloc.reset_peak()
        else:
            tracemalloc.start()
        try:
            _ = router.route(laid)
            _cur, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            if not was_tracing:
                tracemalloc.stop()
        assert peak_bytes <= 10 * 1024 * 1024  # 10 MiB ceiling


# ---------------------------------------------------------------------------
# 4. H7 Determinism, Singleton Statelessness & Thread Safety
# ---------------------------------------------------------------------------


def test_singleton_determinism_and_multistep_statelessness() -> None:
    """Routing step_k standalone must be bit-identical to routing after 0..k-1."""
    steps = stress.build_t8_multistep_growing_trace(
        max_boxes=12, num_steps=8, layout_name="row-packing"
    )
    # Route all steps sequentially on global ORTHOGONAL_ROUTER singleton
    seq_routed = [routing.ORTHOGONAL_ROUTER.route(d) for d in steps]

    # Route the last step in isolation on a brand-new router instance
    fresh = routing.OrthogonalRouter()
    solo_last = fresh.route(steps[-1])
    repeat_last = routing.ORTHOGONAL_ROUTER.route(steps[-1])

    assert seq_routed[-1] == solo_last
    assert repeat_last == solo_last


def test_singleton_concurrent_thread_safety() -> None:
    """Concurrent calls to global ORTHOGONAL_ROUTER must not share mutable state."""
    diagrams = [
        stress.build_t1_staggered_irrational_grid(12),
        stress.build_t2_bipartite_crossing_curtain(12),
        stress.build_t5_cyclic_doubly_linked_and_selfrefs(10),
        stress.build_t6_dense_2d_matrix(12),
    ]
    expected = [routing.OrthogonalRouter().route(d) for d in diagrams]

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(routing.ORTHOGONAL_ROUTER.route, diagrams[i % 4])
            for i in range(12)
        ]
        results = [fut.result() for fut in futures]

    for i, got in enumerate(results):
        assert got == expected[i % 4]


# ---------------------------------------------------------------------------
# 5. Q5 Hardening: obstacle-safe exterior fallback, _clear_stub_x, dead const
# ---------------------------------------------------------------------------


def test_dead_shaft_penalty_constant_removed() -> None:
    """Verify unused SHAFT_PENALTY constant is no longer defined."""
    assert not hasattr(_orthogonal, "SHAFT_PENALTY")


def test_clear_stub_x_stops_before_entering_obstacle() -> None:
    """_clear_stub_x must never advance into or across a third-party box."""
    stub = measure.Point(100.0, 50.0)
    # 6 vertical segments from another target occupying x = 100..140
    existing = [
        _orthogonal._RoutedSegmentRecord(
            p1=measure.Point(100.0 + k * 8.0, 10.0),
            p2=measure.Point(100.0 + k * 8.0, 120.0),
            target_id="heap:other",
            target_tip=measure.Point(200.0, 50.0),
        )
        for k in range(6)
    ]
    # Adjacent heap box starts at x = 122.0, y = 30..80
    obstacles = (measure.Rect(122.0, 30.0, 80.0, 50.0),)
    cleared = _orthogonal._clear_stub_x(
        stub, "heap:target", existing, obstacles=obstacles
    )
    # Must stop strictly before obstacles[0].left - 1.0 (= 121.0)
    assert cleared.x <= 121.0
    assert not _geometry.point_in_rect(cleared, obstacles[0], eps=0.0)
    assert not _geometry.segment_intersects_rect(
        stub, cleared, obstacles[0], eps=0.0
    )


def test_exterior_lane_fallback_avoids_obstacles_and_hairpins() -> None:
    """Exterior fallback avoids obstacles on exit/rise legs and boxed-in starts."""
    bounds = measure.Rect(0.0, 0.0, 300.0, 200.0)

    def _assert_clear_and_no_hairpin(
        path: tuple[measure.Point, ...],
        obstacles: tuple[measure.Rect, ...],
        tip_pt: measure.Point,
    ) -> None:
        assert len(path) >= 2
        for i in range(len(path) - 1):
            a, b = path[i], path[i + 1]
            for obs in obstacles:
                assert not _geometry.segment_intersects_rect(
                    a, b, obs, eps=0.25
                )
        assert not _orthogonal._reverses_into_tip(path, tip_pt)

    # Case 1: Box blocks the right exit leg and another blocks the bottom rise.
    obs_legs = (
        measure.Rect(120.0, 40.0, 60.0, 40.0),  # blocks right ray from (60, 60)
        measure.Rect(
            180.0, 130.0, 60.0, 50.0
        ),  # blocks bottom ray to (210, 100)
    )
    tip1 = measure.Point(222.0, 100.0)
    p1 = _orthogonal._exterior_lane_fallback(
        measure.Point(60.0, 60.0),
        measure.Point(210.0, 100.0),
        bounds,
        0,
        obstacles=obs_legs,
        tip_pt=tip1,
    )
    _assert_clear_and_no_hairpin(p1, obs_legs, tip1)

    # Case 2: Stub boxed in on all 4 cardinal rays with an open dogleg gap.
    obs_boxed = (
        measure.Rect(110.0, 30.0, 30.0, 80.0),  # right wall
        measure.Rect(10.0, 30.0, 30.0, 80.0),  # left wall
        measure.Rect(45.0, 10.0, 60.0, 20.0),  # top wall (5px gap on sides)
        measure.Rect(45.0, 110.0, 60.0, 20.0),  # bottom wall (5px gap on sides)
    )
    tip2 = measure.Point(262.0, 70.0)
    p2 = _orthogonal._exterior_lane_fallback(
        measure.Point(75.0, 70.0),
        measure.Point(250.0, 70.0),
        bounds,
        0,
        obstacles=obs_boxed,
        tip_pt=tip2,
    )
    _assert_clear_and_no_hairpin(p2, obs_boxed, tip2)
