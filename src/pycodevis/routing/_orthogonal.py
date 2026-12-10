"""Orthogonal visibility-graph A* connector router with snapped merge buses."""

import heapq
import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pycodevis import layout, measure
from pycodevis.routing import _base, _geometry

BEND_PENALTY = 18.0
SHAFT_PENALTY = 48.0
DIFF_TARGET_SHAFT_PENALTY = 400.0
CROSSING_PENALTY = 120.0
MAX_ASTAR_EXPANSIONS = 10_000
SOURCE_EXIT_GAP = 10.0
TARGET_APPROACH_GAP = 12.0
BUS_GAP = 18.0
BUS_SPLIT_STEP = 8.0
MIN_PERP_STEM = 12.0
ELBOW_RADIUS = 8.0
ARROW_RETRACT = _geometry.ARROW_LENGTH * 0.55


@dataclass(frozen=True)
class _RoutedSegmentRecord:
    """Previously routed shaft segment recorded for clearance checks."""

    p1: measure.Point
    p2: measure.Point
    target_id: str
    target_tip: measure.Point


@dataclass(frozen=True)
class _PortMeta:
    """Precomputed anchor, exit stub, and arrival side for one connector."""

    dot: measure.Point
    stub: measure.Point
    side: str
    is_self: bool


@dataclass(frozen=True)
class _TrunkPlan:
    """Planned merge-bus geometry for one ``(target_id, side, is_active)``."""

    target_id: str
    side: str
    is_active: bool
    bus_coord: float
    join_point: measure.Point
    tip_point: measure.Point
    arrowhead: _base.ArrowHead
    members: tuple[measure.PortSpec, ...]


def _order_ports(
    diagram: layout.LaidOutDiagram,
    box_map: Mapping[str, layout.PlacedBox],
) -> list[measure.PortSpec]:
    """Order connectors deterministically: stack-first, then shortest heap.

    Args:
        diagram: Positioned diagram.
        box_map: Map of box IDs to placed boxes.

    Returns:
        Ordered list of valid connectors.
    """
    valid: list[measure.PortSpec] = [
        p
        for p in diagram.measured.connectors
        if p.owner_id in box_map and p.target_id in box_map
    ]

    def _key(port: measure.PortSpec) -> tuple[int, float, float, float, str]:
        owner = box_map[port.owner_id]
        target = box_map[port.target_id]
        sx = owner.x + port.local_anchor.x
        sy = owner.y + port.local_anchor.y
        tx = target.body_bounds.left
        ty = target.body_bounds.cy
        dist = abs(tx - sx) + abs(ty - sy)
        if port.is_stack:
            return (0, sy, sx, dist, port.id)
        return (1, dist, sy, sx, port.id)

    return sorted(valid, key=_key)


def _bottom_corridor_open(
    target_box: layout.PlacedBox,
    all_boxes: Sequence[layout.PlacedBox],
) -> bool:
    """Return whether a horizontal corridor directly below ``target_box`` is open.

    Args:
        target_box: Target heap box.
        all_boxes: All placed boxes in the diagram.

    Returns:
        ``True`` if no other box intersects the bottom stem band.
    """
    band = measure.Rect(
        x=target_box.body_bounds.left,
        y=target_box.bounds.bottom + 2.0,
        width=target_box.body_bounds.width,
        height=MIN_PERP_STEM + 4.0,
    )
    return not any(
        pb.box.id != target_box.box.id and pb.bounds.intersects(band)
        for pb in all_boxes
    )


def _classify_arrival_side(
    stub_pt: measure.Point,
    target_box: layout.PlacedBox,
    all_boxes: Sequence[layout.PlacedBox],
    *,
    is_self: bool,
) -> str:
    """Classify the arrival side (``"left"`` or ``"bottom"``) for a connector.

    Args:
        stub_pt: Source exit coordinate outside the owner box.
        target_box: Placed target heap box.
        all_boxes: All placed boxes in the diagram.
        is_self: ``True`` when owner and target are the same box.

    Returns:
        ``"bottom"`` or ``"left"``.
    """
    body = target_box.body_bounds
    if is_self:
        return (
            "bottom" if _bottom_corridor_open(target_box, all_boxes) else "left"
        )
    if stub_pt.x <= body.left - 4.0:
        return "left"
    if stub_pt.y < target_box.bounds.top:
        return "left"
    if stub_pt.y > target_box.bounds.bottom and stub_pt.x > body.left:
        return "bottom"
    if stub_pt.x >= body.right + 4.0:
        return "bottom"
    return "left"


def _segment_hits_any(
    p1: measure.Point,
    p2: measure.Point,
    obstacles: Sequence[measure.Rect],
) -> bool:
    """Return whether segment ``p1->p2`` intersects any obstacle rect."""
    return any(
        _geometry.segment_intersects_rect(p1, p2, obs) for obs in obstacles
    )


def _seg_crosses_diff_target(
    p1: measure.Point,
    p2: measure.Point,
    existing: Sequence[_RoutedSegmentRecord],
    target_id: str,
) -> int:
    """Count intersections of ``p1->p2`` with different-target routed shafts.

    Args:
        p1: Segment start.
        p2: Segment end.
        existing: Previously committed shaft segments.
        target_id: Destination box ID of the candidate segment.

    Returns:
        Number of different-target segments intersecting ``p1->p2``.
    """
    count = 0
    for rec in existing:
        if rec.target_id == target_id:
            continue
        if _geometry.segment_to_segment_distance(p1, p2, rec.p1, rec.p2) < 1e-3:
            count += 1
    return count


def _count_diff_target_crossings(
    pts: Sequence[measure.Point],
    existing: Sequence[_RoutedSegmentRecord],
    target_id: str,
) -> int:
    """Count total different-target crossings across a polyline.

    Args:
        pts: Polyline vertices.
        existing: Previously committed shaft segments.
        target_id: Destination box ID.

    Returns:
        Total crossing count.
    """
    return sum(
        _seg_crosses_diff_target(pts[i], pts[i + 1], existing, target_id)
        for i in range(len(pts) - 1)
    )


def _polyline_length(pts: Sequence[measure.Point]) -> float:
    """Compute Manhattan length of a polyline.

    Args:
        pts: Polyline vertices.

    Returns:
        Sum of axis-aligned segment lengths.
    """
    return sum(
        abs(pts[i + 1].x - pts[i].x) + abs(pts[i + 1].y - pts[i].y)
        for i in range(len(pts) - 1)
    )


def _segment_conflicts_with_shafts(
    p1: measure.Point,
    p2: measure.Point,
    *,
    target_id: str,
    target_tip: measure.Point,
    existing: Sequence[_RoutedSegmentRecord],
) -> bool:
    """Check whether ``p1->p2`` violates parallel shaft clearance.

    Args:
        p1: Segment start.
        p2: Segment end.
        target_id: Destination heap box ID.
        target_tip: Destination boundary tip.
        existing: Previously routed shaft records.

    Returns:
        ``True`` if ``p1->p2`` runs too close to an existing parallel shaft.
    """
    for rec in existing:
        if not _geometry.segments_are_near_parallel(p1, p2, rec.p1, rec.p2):
            continue
        dist = _geometry.segment_to_segment_distance(p1, p2, rec.p1, rec.p2)
        if dist >= _geometry.SHAFT_CLEARANCE - 1e-3:
            continue
        # Allow aliased shafts converging into the same target within 16 px.
        if rec.target_id == target_id and (
            math.hypot(p2.x - target_tip.x, p2.y - target_tip.y)
            <= _geometry.ALIAS_CORRIDOR_PX
            and math.hypot(
                rec.p2.x - rec.target_tip.x, rec.p2.y - rec.target_tip.y
            )
            <= _geometry.ALIAS_CORRIDOR_PX
        ):
            continue
        return True
    return False


def _polyline_clear(
    pts: Sequence[measure.Point],
    obstacles: Sequence[measure.Rect],
    *,
    target_id: str,
    target_tip: measure.Point,
    existing: Sequence[_RoutedSegmentRecord],
    check_shafts: bool = True,
) -> bool:
    """Return whether every segment in ``pts`` avoids obstacles and shafts."""
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        if _segment_hits_any(a, b, obstacles):
            return False
        if check_shafts and _segment_conflicts_with_shafts(
            a,
            b,
            target_id=target_id,
            target_tip=target_tip,
            existing=existing,
        ):
            return False
    return True


def _try_fast_candidates(
    stub_pt: measure.Point,
    approach_pt: measure.Point,
    obstacles: Sequence[measure.Rect],
    *,
    target_id: str,
    target_tip: measure.Point,
    existing: Sequence[_RoutedSegmentRecord],
    allow_crossings: bool = False,
) -> tuple[measure.Point, ...] | None:
    """Score 0-bend, 1-bend, and dogleg 2-bend orthogonal candidates.

    Prefers zero different-target crossings, then fewest bends, then shortest
    length. When ``allow_crossings`` is ``False`` and every clear candidate
    crosses a different-target arrow, returns ``None`` so crossing-aware A*
    can search for a non-crossing detour.

    Args:
        stub_pt: Unquantized point just outside the source box.
        approach_pt: Unquantized point just outside the target arrival side.
        obstacles: Expanded obstacle rectangles.
        target_id: Destination heap box ID.
        target_tip: Destination boundary tip.
        existing: Previously routed segment records.
        allow_crossings: Accept crossing candidates when ``True``.

    Returns:
        Best clear polyline from ``stub_pt`` to ``approach_pt``, or ``None``.
    """
    candidates: list[tuple[measure.Point, ...]] = []
    if abs(stub_pt.y - approach_pt.y) <= 1e-6:
        candidates.append((stub_pt, approach_pt))
    else:
        candidates.extend((
            (stub_pt, measure.Point(approach_pt.x, stub_pt.y), approach_pt),
            (stub_pt, measure.Point(stub_pt.x, approach_pt.y), approach_pt),
        ))
        mid_x = (stub_pt.x + approach_pt.x) / 2.0
        for dx in (0.0, -10.0, 10.0, -20.0, 20.0):
            cx = mid_x + dx
            candidates.append((
                stub_pt,
                measure.Point(cx, stub_pt.y),
                measure.Point(cx, approach_pt.y),
                approach_pt,
            ))
        mid_y = (stub_pt.y + approach_pt.y) / 2.0
        for dy in (0.0, -12.0, 12.0, -24.0, 24.0):
            cy = mid_y + dy
            candidates.append((
                stub_pt,
                measure.Point(stub_pt.x, cy),
                measure.Point(approach_pt.x, cy),
                approach_pt,
            ))

    best: tuple[tuple[int, int, float], tuple[measure.Point, ...]] | None = None
    for cand in candidates:
        simp = _geometry.simplify_polyline(cand)
        if not _polyline_clear(
            simp,
            obstacles,
            target_id=target_id,
            target_tip=target_tip,
            existing=existing,
            check_shafts=True,
        ):
            continue
        crossings = _count_diff_target_crossings(simp, existing, target_id)
        score = (crossings, max(0, len(simp) - 2), _polyline_length(simp))
        if best is None or score < best[0]:
            best = (score, simp)

    if best is None:
        return None
    if not allow_crossings and best[0][0] > 0:
        return None
    return best[1]


def build_visibility_graph(
    start: measure.Point,
    goal: measure.Point,
    obstacles: Sequence[measure.Rect],
    *,
    diagram_bounds: measure.Rect,
) -> tuple[
    tuple[measure.Point, ...],
    dict[int, list[tuple[int, float, int]]],
    int,
    int,
]:
    """Build a sparse orthogonal visibility graph between ``start`` and ``goal``.

    Interior obstacle coordinates are quantized to ``1/1024 px`` while
    ``start`` and ``goal`` remain exact unquantized points.

    Args:
        start: Exact starting node coordinate.
        goal: Exact goal node coordinate.
        obstacles: Expanded obstacle rectangles to stay outside of.
        diagram_bounds: Global bounding rectangle for perimeter grid lines.

    Returns:
        Tuple ``(nodes, adjacency, start_idx, goal_idx)`` where each adjacency
        entry is ``(neighbor_idx, edge_length, direction_code)`` with direction
        codes ``0=+x, 1=-x, 2=+y, 3=-y``.
    """
    margin = _geometry.EXTERIOR_MARGIN
    xs_set: set[float] = {
        start.x,
        goal.x,
        _geometry.quantize_coord(diagram_bounds.left - margin),
        _geometry.quantize_coord(diagram_bounds.right + margin),
    }
    ys_set: set[float] = {
        start.y,
        goal.y,
        _geometry.quantize_coord(diagram_bounds.top - margin),
        _geometry.quantize_coord(diagram_bounds.bottom + margin),
    }
    for obs in obstacles:
        xs_set.add(_geometry.quantize_coord(obs.left))
        xs_set.add(_geometry.quantize_coord(obs.right))
        ys_set.add(_geometry.quantize_coord(obs.top))
        ys_set.add(_geometry.quantize_coord(obs.bottom))

    xs = sorted(xs_set)
    ys = sorted(ys_set)

    coord_to_idx: dict[tuple[float, float], int] = {}
    nodes: list[measure.Point] = []
    grid_rows: dict[int, list[tuple[int, int]]] = {}
    grid_cols: dict[int, list[tuple[int, int]]] = {}

    for yi, y in enumerate(ys):
        for xi, x in enumerate(xs):
            pt = measure.Point(x, y)
            is_endpoint = (
                abs(x - start.x) < 1e-9 and abs(y - start.y) < 1e-9
            ) or (abs(x - goal.x) < 1e-9 and abs(y - goal.y) < 1e-9)
            if not is_endpoint and any(
                _geometry.point_in_rect(pt, obs) for obs in obstacles
            ):
                continue
            idx = len(nodes)
            nodes.append(pt)
            coord_to_idx[x, y] = idx
            grid_rows.setdefault(yi, []).append((xi, idx))
            grid_cols.setdefault(xi, []).append((yi, idx))

    start_idx = coord_to_idx[start.x, start.y]
    goal_idx = coord_to_idx[goal.x, goal.y]

    adj: dict[int, list[tuple[int, float, int]]] = {}

    def _add_edge(u: int, v: int, dist: float, d_uv: int, d_vu: int) -> None:
        adj.setdefault(u, []).append((v, dist, d_uv))
        adj.setdefault(v, []).append((u, dist, d_vu))

    for row_items in grid_rows.values():
        for pos in range(len(row_items) - 1):
            _, u = row_items[pos]
            _, v = row_items[pos + 1]
            pu, pv = nodes[u], nodes[v]
            if not _segment_hits_any(pu, pv, obstacles):
                _add_edge(u, v, abs(pv.x - pu.x), 0, 1)

    for col_items in grid_cols.values():
        for pos in range(len(col_items) - 1):
            _, u = col_items[pos]
            _, v = col_items[pos + 1]
            pu, pv = nodes[u], nodes[v]
            if not _segment_hits_any(pu, pv, obstacles):
                _add_edge(u, v, abs(pv.y - pu.y), 2, 3)

    return (tuple(nodes), adj, start_idx, goal_idx)


def solve_orthogonal_astar(
    nodes: Sequence[measure.Point],
    adj: Mapping[int, Sequence[tuple[int, float, int]]],
    start_idx: int,
    goal_idx: int,
    *,
    bend_penalty: float = BEND_PENALTY,
    shaft_penalty: float = DIFF_TARGET_SHAFT_PENALTY,
    crossing_penalty: float = CROSSING_PENALTY,
    max_expansions: int = MAX_ASTAR_EXPANSIONS,
    target_id: str = "",
    target_tip: measure.Point | None = None,
    existing: Sequence[_RoutedSegmentRecord] = (),
) -> tuple[measure.Point, ...] | None:
    """Solve shortest-cost bend-penalized path on a visibility graph with A*.

    State is ``(node_idx, incoming_dir)`` where ``incoming_dir == -1`` at start.
    The priority queue stores ``(f_score, tie_counter, state)`` so no
    non-orderable payload is ever compared in ``heapq``.

    Args:
        nodes: Graph node coordinates.
        adj: Adjacency map ``u -> [(v, length, direction)]``.
        start_idx: Starting node index.
        goal_idx: Destination node index.
        bend_penalty: Fixed additive cost for each 90-degree direction change.
        shaft_penalty: Additive penalty for violating ``SHAFT_CLEARANCE``.
        crossing_penalty: Additive penalty per different-target crossing.
        max_expansions: Hard cap on popped states before returning ``None``.
        target_id: Target box ID for alias corridor exception.
        target_tip: Target boundary tip for alias corridor exception.
        existing: Previously routed shafts for clearance/crossing penalties.

    Returns:
        Shortest path vertex tuple, or ``None`` if unreachable or capped.
    """
    goal_pt = nodes[goal_idx]
    tip = target_tip or goal_pt

    def _heuristic(idx: int) -> float:
        pt = nodes[idx]
        return abs(pt.x - goal_pt.x) + abs(pt.y - goal_pt.y)

    start_state = (start_idx, -1)
    g_score: dict[tuple[int, int], float] = {start_state: 0.0}
    parent: dict[tuple[int, int], tuple[int, int] | None] = {start_state: None}
    counter = itertools.count()
    open_heap: list[tuple[float, int, tuple[int, int]]] = [
        (_heuristic(start_idx), next(counter), start_state)
    ]

    expansions = 0
    while open_heap and expansions < max_expansions:
        _f, _tie, state = heapq.heappop(open_heap)
        expansions += 1
        u, prev_dir = state
        if u == goal_idx:
            rev: list[measure.Point] = []
            cur: tuple[int, int] | None = state
            while cur is not None:
                rev.append(nodes[cur[0]])
                cur = parent[cur]
            rev.reverse()
            return _geometry.simplify_polyline(rev)

        cur_g = g_score[state]
        for v, length, edge_dir in adj.get(u, ()):
            turn_cost = (
                bend_penalty if prev_dir != -1 and prev_dir != edge_dir else 0.0
            )
            shaft_cost = 0.0
            cross_cost = 0.0
            if existing:
                if _segment_conflicts_with_shafts(
                    nodes[u],
                    nodes[v],
                    target_id=target_id,
                    target_tip=tip,
                    existing=existing,
                ):
                    shaft_cost = shaft_penalty
                if crossing_penalty > 0.0:
                    cross_cost = crossing_penalty * _seg_crosses_diff_target(
                        nodes[u], nodes[v], existing, target_id
                    )

            cand_g = cur_g + length + turn_cost + shaft_cost + cross_cost
            nxt = (v, edge_dir)
            if cand_g < g_score.get(nxt, math.inf):
                g_score[nxt] = cand_g
                parent[nxt] = state
                heapq.heappush(
                    open_heap,
                    (cand_g + _heuristic(v), next(counter), nxt),
                )
    return None


def _exterior_lane_fallback(
    stub_pt: measure.Point,
    approach_pt: measure.Point,
    diagram_bounds: measure.Rect,
    lane_index: int,
) -> tuple[measure.Point, ...]:
    """Route around the exterior bottom/right perimeter on a dedicated lane.

    Args:
        stub_pt: Source exit coordinate.
        approach_pt: Target approach coordinate.
        diagram_bounds: Global bounding box of all diagram boxes.
        lane_index: Dedicated fallback lane index (0, 1, 2, ...).

    Returns:
        Simplified exterior orthogonal polyline from ``stub_pt`` to
        ``approach_pt``.
    """
    stride = _geometry.SHAFT_CLEARANCE + _geometry.STROKE_WIDTH
    offset = _geometry.EXTERIOR_MARGIN + lane_index * stride
    right_x = diagram_bounds.right + offset
    bottom_y = diagram_bounds.bottom + offset
    return _geometry.simplify_polyline((
        stub_pt,
        measure.Point(right_x, stub_pt.y),
        measure.Point(right_x, bottom_y),
        measure.Point(approach_pt.x, bottom_y),
        approach_pt,
    ))


def _expanded_obstacles_for(
    all_boxes: Sequence[layout.PlacedBox],
    start: measure.Point,
    goal: measure.Point,
) -> list[measure.Rect]:
    """Build obstacle rects expanded by ``OBSTACLE_PAD`` while freeing endpoints.

    Args:
        all_boxes: Placed boxes in the diagram.
        start: Unquantized path start point.
        goal: Unquantized path end point.

    Returns:
        List of obstacle rectangles safe for routing between ``start`` and
        ``goal``.
    """
    out: list[measure.Rect] = []
    for pb in all_boxes:
        exp = pb.bounds.expand(_geometry.OBSTACLE_PAD)
        if not _geometry.point_in_rect(
            start, exp
        ) and not _geometry.point_in_rect(goal, exp):
            out.append(exp)
        else:
            out.append(pb.bounds)
    return out


def _clear_stub_x(
    stub: measure.Point,
    target_id: str,
    existing: Sequence[_RoutedSegmentRecord],
) -> measure.Point:
    """Stagger ``stub.x`` outward if another target occupies that vertical line.

    Args:
        stub: Initial source exit coordinate.
        target_id: Destination heap box ID.
        existing: Previously committed shaft segments.

    Returns:
        Cleared exit stub coordinate.
    """
    cur_x = stub.x
    for _ in range(6):
        conflict = False
        for rec in existing:
            if rec.target_id == target_id:
                continue
            if (
                abs(rec.p1.x - rec.p2.x) < 1e-3
                and abs(rec.p1.x - cur_x) < _geometry.SHAFT_CLEARANCE
            ):
                lo = min(rec.p1.y, rec.p2.y)
                hi = max(rec.p1.y, rec.p2.y)
                if lo - 24.0 <= stub.y <= hi + 24.0:
                    conflict = True
                    break
        if not conflict:
            break
        cur_x += BUS_SPLIT_STEP
    return measure.Point(cur_x, stub.y)


def _format_flared_branch(
    pts: tuple[measure.Point, ...],
    join_pt: measure.Point,
    stem_start: measure.Point,
    ux: float,
    uy: float,
    elbow_advance: float,
    raw_obstacles: Sequence[measure.Rect],
) -> tuple[str, tuple[measure.Point, ...]]:
    """Build SVG path for a trunk branch with a generous ``Q`` flare at ``jpt``.

    Args:
        pts: Simplified branch polyline ending at ``join_pt``.
        join_pt: Trunk merge coordinate.
        stem_start: Point along perpendicular trunk where straight stem begins.
        ux: Unit X vector pointing from ``join_pt`` toward ``tip_pt``.
        uy: Unit Y vector pointing from ``join_pt`` toward ``tip_pt``.
        elbow_advance: Distance between ``join_pt`` and ``stem_start``.
        raw_obstacles: Unpadded obstacle rectangles.

    Returns:
        Tuple ``(path_d, full_branch_polyline)``.
    """
    pts_final = _geometry.simplify_polyline((*pts, stem_start))
    if len(pts) < 2 or elbow_advance <= 1e-3:
        path_d, _r = _geometry.select_rounded_path(pts_final, raw_obstacles)
        return (path_d, pts_final)

    prev_p = pts[-2]
    in_dx = join_pt.x - prev_p.x
    in_dy = join_pt.y - prev_p.y
    in_len = math.hypot(in_dx, in_dy)
    is_collinear = (
        in_len > 1e-6
        and abs((in_dx / in_len) * ux + (in_dy / in_len) * uy) > 0.99
    )
    if is_collinear:
        path_d, _r = _geometry.select_rounded_path(pts_final, raw_obstacles)
        return (path_d, pts_final)

    r_flare = min(elbow_advance, in_len * 0.65)
    entry_pt = measure.Point(
        join_pt.x - (in_dx / in_len) * r_flare,
        join_pt.y - (in_dy / in_len) * r_flare,
    )
    exit_pt = measure.Point(
        join_pt.x + ux * r_flare,
        join_pt.y + uy * r_flare,
    )
    prefix_pts = _geometry.simplify_polyline((*pts[:-1], entry_pt))
    prefix_d, _r = _geometry.select_rounded_path(prefix_pts, raw_obstacles)
    path_d = (
        f"{prefix_d} "
        f"Q {join_pt.x:.2f} {join_pt.y:.2f} {exit_pt.x:.2f} {exit_pt.y:.2f}"
    )
    if r_flare < elbow_advance - 0.1:
        path_d += f" L {stem_start.x:.2f} {stem_start.y:.2f}"
    return (path_d, pts_final)


def _plan_slots_and_trunks(
    ordered_ports: Sequence[measure.PortSpec],
    port_meta: Mapping[str, _PortMeta],
    box_map: Mapping[str, layout.PlacedBox],
    all_boxes: Sequence[layout.PlacedBox],
    *,
    join_arrows: bool,
) -> tuple[
    dict[str, tuple[measure.Point, measure.Point]],
    list[_TrunkPlan],
]:
    """Allocate per-``(target_id, side)`` slots and activity-split merge buses.

    Args:
        ordered_ports: Deterministically ordered connector ports.
        port_meta: Precomputed source anchors, stubs, and arrival sides.
        box_map: Mapping from box ID to ``PlacedBox``.
        all_boxes: All placed boxes in the diagram.
        join_arrows: Whether same-side same-activity connectors may join.

    Returns:
        Tuple ``(port_arrival_map, trunk_plans)``.
    """
    side_slots: dict[
        tuple[str, str],
        list[tuple[str, float, list[measure.PortSpec], bool]],
    ] = {}

    if join_arrows:
        groups: dict[tuple[str, str, bool], list[measure.PortSpec]] = {}
        solo_ports: list[measure.PortSpec] = []
        for port in ordered_ports:
            meta = port_meta[port.id]
            if meta.is_self and meta.side != "bottom":
                solo_ports.append(port)
            else:
                groups.setdefault(
                    (port.target_id, meta.side, port.is_active), []
                ).append(port)

        for (tid, side, is_act), members in groups.items():
            coords = [
                port_meta[m.id].dot.y
                if side == "left"
                else port_meta[m.id].dot.x
                for m in members
            ]
            desired = sorted(coords)[len(coords) // 2]
            kind = "trunk" if len(members) >= 2 else "solo"
            side_slots.setdefault((tid, side), []).append((
                kind,
                desired,
                members,
                is_act,
            ))
        for sp in solo_ports:
            meta = port_meta[sp.id]
            desired = (
                box_map[sp.target_id].body_bounds.bottom + 50.0
                if meta.is_self
                else meta.dot.y
            )
            side_slots.setdefault((sp.target_id, meta.side), []).append((
                "solo",
                desired,
                [sp],
                sp.is_active,
            ))
    else:
        for port in ordered_ports:
            meta = port_meta[port.id]
            desired = meta.dot.y if meta.side == "left" else meta.dot.x
            side_slots.setdefault((port.target_id, meta.side), []).append((
                "solo",
                desired,
                [port],
                port.is_active,
            ))

    port_arrival: dict[str, tuple[measure.Point, measure.Point]] = {}
    trunk_plans: list[_TrunkPlan] = []

    for (tid, side), items in side_slots.items():
        items.sort(key=lambda item: (item[1], item[2][0].id))
        tb = box_map[tid]
        body = tb.body_bounds
        n = len(items)

        if side == "bottom":
            pad = min(6.0, body.width * 0.25)
            bot_trunks: list[tuple[float, list[measure.PortSpec], bool]] = []
            for idx, (kind, _des, members, is_act) in enumerate(items):
                tx = (
                    body.cx
                    if n == 1
                    else body.left
                    + pad
                    + (body.width - 2.0 * pad) * (idx / (n - 1))
                )
                if kind == "trunk":
                    bot_trunks.append((tx, members, is_act))
                else:
                    tip = measure.Point(tx, body.bottom)
                    app = measure.Point(
                        tx,
                        max(tb.bounds.bottom, body.bottom)
                        + TARGET_APPROACH_GAP,
                    )
                    for m in members:
                        port_arrival[m.id] = (app, tip)

            if bot_trunks:
                below_tops = [
                    pb.bounds.top
                    for pb in all_boxes
                    if pb.box.id != tid
                    and pb.bounds.top > tb.bounds.bottom
                    and pb.bounds.right > tb.bounds.left - 8.0
                    and pb.bounds.left < tb.bounds.right + 8.0
                ]
                min_bus_y = max(tb.bounds.bottom, body.bottom) + MIN_PERP_STEM
                if below_tops and min(below_tops) - 4.0 < min_bus_y:
                    # Gap too narrow for perpendicular stem: dissolve to solos.
                    for tx, members, _is_act in bot_trunks:
                        tip = measure.Point(tx, body.bottom)
                        app = measure.Point(
                            tx,
                            max(tb.bounds.bottom, body.bottom)
                            + TARGET_APPROACH_GAP,
                        )
                        for m in members:
                            port_arrival[m.id] = (app, tip)
                else:
                    base_bus_y = (
                        min(
                            max(tb.bounds.bottom, body.bottom) + BUS_GAP,
                            min(below_tops) - 4.0,
                        )
                        if below_tops
                        else max(tb.bounds.bottom, body.bottom) + BUS_GAP
                    )
                    for rank, (tx, members, is_act) in enumerate(bot_trunks):
                        by = base_bus_y + rank * BUS_SPLIT_STEP
                        tip = measure.Point(tx, body.bottom)
                        jpt = measure.Point(tx, by)
                        head = _geometry.make_arrowhead(jpt, tip)
                        trunk_plans.append(
                            _TrunkPlan(
                                target_id=tid,
                                side="bottom",
                                is_active=is_act,
                                bus_coord=by,
                                join_point=jpt,
                                tip_point=tip,
                                arrowhead=head,
                                members=tuple(members),
                            )
                        )
            continue

        # Left side: allocate Y slots with aligned-axis snapping + clearance nudge.
        pad = min(6.0, body.height * 0.25)
        left_trunks: list[tuple[float, list[measure.PortSpec], bool]] = []
        for idx, (kind, desired, members, is_act) in enumerate(items):
            if n == 1:
                aligned = [
                    port_meta[m.id].dot.y
                    for m in members
                    if body.top + pad
                    <= port_meta[m.id].dot.y
                    <= body.bottom - pad
                    and port_meta[m.id].stub.x <= body.left - BUS_GAP
                ]
                if aligned and kind == "trunk":
                    sy = min(
                        aligned,
                        key=lambda y: (abs(y - desired), abs(y - body.cy), y),
                    )
                else:
                    sy = max(body.top + pad, min(body.bottom - pad, desired))
                    if body.height < 14.0:
                        sy = body.cy
            else:
                sy = (
                    body.top + pad + (body.height - 2.0 * pad) * (idx / (n - 1))
                )
                for m in members:
                    my = port_meta[m.id].dot.y
                    if (
                        abs(my - sy) <= 3.0
                        and body.top + pad <= my <= body.bottom - pad
                    ):
                        sy = my
                        break

            if kind == "trunk":
                left_trunks.append((sy, members, is_act))
            else:
                if n == 1:
                    min_y = body.top + min(5.0, body.height * 0.2)
                    max_y = body.bottom - min(5.0, body.height * 0.2)
                    other_ys = [
                        port_meta[op.id].dot.y
                        for op in ordered_ports
                        if op.target_id != tid
                        and port_meta[op.id].dot.x < body.left
                    ]
                    if any(
                        abs(sy - oy) < _geometry.SHAFT_CLEARANCE + 1.5
                        for oy in other_ys
                    ):
                        sy = max(
                            (min_y, max_y, body.cy),
                            key=lambda cy: min(
                                (abs(cy - oy) for oy in other_ys),
                                default=999.0,
                            ),
                        )
                tip = measure.Point(body.left, sy)
                app = measure.Point(
                    min(tb.bounds.left, body.left) - TARGET_APPROACH_GAP,
                    sy,
                )
                for m in members:
                    port_arrival[m.id] = (app, tip)

        base_bus_x = min(tb.bounds.left, body.left) - BUS_GAP
        if len(left_trunks) == 1:
            sy, members, is_act = left_trunks[0]
            tip = measure.Point(body.left, sy)
            jpt = measure.Point(base_bus_x, sy)
            head = _geometry.make_arrowhead(jpt, tip)
            trunk_plans.append(
                _TrunkPlan(
                    target_id=tid,
                    side="left",
                    is_active=is_act,
                    bus_coord=base_bus_x,
                    join_point=jpt,
                    tip_point=tip,
                    arrowhead=head,
                    members=tuple(members),
                )
            )
        elif len(left_trunks) >= 2:

            def _wrap_span(
                entry: tuple[float, list[measure.PortSpec], bool],
            ) -> tuple[float, str]:
                sy_t, mems, _act = entry
                span = max(abs(port_meta[m.id].dot.y - sy_t) for m in mems)
                return (span, mems[0].id)

            for rank, (sy, members, is_act) in enumerate(
                sorted(left_trunks, key=_wrap_span)
            ):
                bx = base_bus_x - rank * BUS_SPLIT_STEP
                tip = measure.Point(body.left, sy)
                jpt = measure.Point(bx, sy)
                head = _geometry.make_arrowhead(jpt, tip)
                trunk_plans.append(
                    _TrunkPlan(
                        target_id=tid,
                        side="left",
                        is_active=is_act,
                        bus_coord=bx,
                        join_point=jpt,
                        tip_point=tip,
                        arrowhead=head,
                        members=tuple(members),
                    )
                )

    return (port_arrival, trunk_plans)


class OrthogonalRouter:
    """Default orthogonal connector router with snapped merge buses and A*.

    Attributes:
        join_arrows: When ``True`` (default), merge same-side same-activity
            arrows targeting the same object onto an activity-split snapped
            merge bus with a single deduplicated arrowhead.
    """

    def __init__(self, *, join_arrows: bool = True) -> None:
        """Initialize the orthogonal router.

        Args:
            join_arrows: Enable same-side same-activity arrow joining.
        """
        self._join_arrows = join_arrows

    @property
    def join_arrows(self) -> bool:
        """Whether same-side arrow joining is enabled."""
        return self._join_arrows

    @property
    def name(self) -> str:
        """Unique routing identifier."""
        return "orthogonal"

    def route(self, diagram: layout.LaidOutDiagram) -> _base.RoutedDiagram:
        """Route all connectors using orthogonal segments and rounded corners.

        Args:
            diagram: Positioned ``LaidOutDiagram``.

        Returns:
            ``RoutedDiagram`` with obstacle-avoiding orthogonal paths and any
            merged ``SharedTrunk`` instances.
        """
        box_map = diagram.box_map()
        ordered_ports = _order_ports(diagram, box_map)
        if not ordered_ports:
            return _base.RoutedDiagram(laid_out=diagram, edges=(), trunks=())

        all_boxes = diagram.all_boxes()
        raw_obstacles = [pb.bounds for pb in all_boxes]
        diag_bounds = measure.Rect(
            x=min(b.bounds.left for b in all_boxes),
            y=min(b.bounds.top for b in all_boxes),
            width=max(b.bounds.right for b in all_boxes)
            - min(b.bounds.left for b in all_boxes),
            height=max(b.bounds.bottom for b in all_boxes)
            - min(b.bounds.top for b in all_boxes),
        )

        port_meta: dict[str, _PortMeta] = {}
        for port in ordered_ports:
            owner = box_map[port.owner_id]
            target = box_map[port.target_id]
            is_self = port.owner_id == port.target_id
            dot = measure.Point(
                owner.x + port.local_anchor.x,
                owner.y + port.local_anchor.y,
            )
            src_right = owner.x + port.local_source_box.right
            stub = measure.Point(
                max(owner.bounds.right, src_right) + SOURCE_EXIT_GAP,
                dot.y,
            )
            side = _classify_arrival_side(
                stub, target, all_boxes, is_self=is_self
            )
            port_meta[port.id] = _PortMeta(
                dot=dot, stub=stub, side=side, is_self=is_self
            )

        port_arrival, trunk_plans = _plan_slots_and_trunks(
            ordered_ports,
            port_meta,
            box_map,
            all_boxes,
            join_arrows=self._join_arrows,
        )

        existing_records: list[_RoutedSegmentRecord] = []
        edges_by_port: dict[str, _base.RoutedEdge] = {}
        routed_trunks: list[_base.SharedTrunk] = []
        fallback_lane = 0

        def _trunk_priority(plan: _TrunkPlan) -> tuple[int, str]:
            if plan.side == "bottom":
                return (0, plan.target_id)
            all_direct = all(
                port_meta[m.id].stub.x <= plan.bus_coord for m in plan.members
            )
            return (1 if all_direct else 2, plan.target_id)

        for plan in sorted(trunk_plans, key=_trunk_priority):
            tb = box_map[plan.target_id]
            jpt = plan.join_point
            tip_pt = plan.tip_point
            head = plan.arrowhead

            # Narrow-corridor guard on left side: dissolve if bus lies left of
            # all direct member stubs.
            direct_stubs = [
                port_meta[m.id].stub.x
                for m in plan.members
                if port_meta[m.id].stub.x < tb.body_bounds.left
            ]
            if (
                plan.side == "left"
                and direct_stubs
                and plan.bus_coord < min(direct_stubs)
            ):
                for m in plan.members:
                    app = measure.Point(
                        min(tb.bounds.left, tb.body_bounds.left)
                        - TARGET_APPROACH_GAP,
                        tip_pt.y,
                    )
                    port_arrival[m.id] = (app, tip_pt)
                continue

            eligible: list[
                tuple[measure.PortSpec, tuple[measure.Point, ...]]
            ] = []
            excluded: list[measure.PortSpec] = []

            for m in plan.members:
                meta = port_meta[m.id]
                dot = meta.dot
                stub = _clear_stub_x(
                    meta.stub, plan.target_id, existing_records
                )
                obs_other = [
                    pb.bounds
                    for pb in all_boxes
                    if pb.box.id not in {m.owner_id, plan.target_id}
                ]
                if plan.side == "left" and stub.x <= plan.bus_coord:
                    tap = measure.Point(plan.bus_coord, dot.y)
                    if not _segment_hits_any(
                        stub, tap, obs_other
                    ) and not _segment_hits_any(tap, jpt, raw_obstacles):
                        eligible.append((
                            m,
                            _geometry.simplify_polyline((dot, stub, tap, jpt)),
                        ))
                        continue
                elif plan.side == "bottom":
                    tap = measure.Point(stub.x, plan.bus_coord)
                    if not _segment_hits_any(
                        stub, tap, obs_other
                    ) and not _segment_hits_any(tap, jpt, raw_obstacles):
                        eligible.append((
                            m,
                            _geometry.simplify_polyline((dot, stub, tap, jpt)),
                        ))
                        continue

                # Indirect member: route via crossing-aware A* with detour gate.
                exp_obs = _expanded_obstacles_for(all_boxes, stub, jpt)
                mid = _try_fast_candidates(
                    stub,
                    jpt,
                    exp_obs,
                    target_id=plan.target_id,
                    target_tip=tip_pt,
                    existing=existing_records,
                )
                if mid is None:
                    nodes, adj, s_idx, g_idx = build_visibility_graph(
                        stub, jpt, exp_obs, diagram_bounds=diag_bounds
                    )
                    mid = solve_orthogonal_astar(
                        nodes,
                        adj,
                        s_idx,
                        g_idx,
                        target_id=plan.target_id,
                        target_tip=tip_pt,
                        existing=existing_records,
                    )
                if mid is not None:
                    joined_pts = _geometry.simplify_polyline((dot, *mid))
                    solo_dist = abs(jpt.x - stub.x) + abs(jpt.y - stub.y)
                    if _polyline_length(mid) <= 1.25 * solo_dist + 80.0:
                        eligible.append((m, joined_pts))
                        continue
                excluded.append(m)

            if len(eligible) < 2:
                # Dissolve trunk; every member routes independently.
                for m in plan.members:
                    if plan.side == "left":
                        app = measure.Point(
                            min(tb.bounds.left, tb.body_bounds.left)
                            - TARGET_APPROACH_GAP,
                            tip_pt.y,
                        )
                    else:
                        app = measure.Point(
                            tip_pt.x,
                            max(tb.bounds.bottom, tb.body_bounds.bottom)
                            + TARGET_APPROACH_GAP,
                        )
                    port_arrival[m.id] = (app, tip_pt)
                continue

            for m in excluded:
                if plan.side == "left":
                    app = measure.Point(
                        min(tb.bounds.left, tb.body_bounds.left)
                        - TARGET_APPROACH_GAP,
                        tip_pt.y,
                    )
                else:
                    app = measure.Point(
                        tip_pt.x,
                        max(tb.bounds.bottom, tb.body_bounds.bottom)
                        + TARGET_APPROACH_GAP,
                    )
                port_arrival[m.id] = (app, tip_pt)

            # Commit SharedTrunk perpendicular stem + single ArrowHead.
            dx = tip_pt.x - jpt.x
            dy = tip_pt.y - jpt.y
            slen = math.hypot(dx, dy)
            ux, uy = (dx / slen, dy / slen) if slen > 1e-6 else (1.0, 0.0)
            elbow_adv = min(
                ELBOW_RADIUS,
                max(0.0, slen - (_geometry.ARROW_LENGTH + 3.5)),
            )
            stem_start = measure.Point(
                jpt.x + ux * elbow_adv,
                jpt.y + uy * elbow_adv,
            )
            retracted = measure.Point(
                tip_pt.x - ux * ARROW_RETRACT,
                tip_pt.y - uy * ARROW_RETRACT,
            )
            act_tag = "active" if plan.is_active else "inactive"
            trunk_id = f"trunk:{plan.target_id}:{plan.side}:{act_tag}"
            trunk_d = (
                f"M {stem_start.x:.2f} {stem_start.y:.2f} "
                f"L {retracted.x:.2f} {retracted.y:.2f}"
            )
            tbounds = _geometry.edge_bounds(
                dot=jpt,
                arrowhead=head,
                polyline=(jpt, tip_pt),
                curves=(),
            )
            routed_trunks.append(
                _base.SharedTrunk(
                    id=trunk_id,
                    target_id=plan.target_id,
                    edge_ids=tuple(m.id for m, _ in eligible),
                    is_active=plan.is_active,
                    join_point=jpt,
                    path_d=trunk_d,
                    arrowhead=head,
                    polyline=(stem_start, tip_pt),
                    curves=(),
                    bounds=tbounds,
                )
            )
            existing_records.append(
                _RoutedSegmentRecord(
                    p1=jpt,
                    p2=tip_pt,
                    target_id=plan.target_id,
                    target_tip=tip_pt,
                )
            )

            for m, pts in eligible:
                dot = pts[0]
                path_d, pts_final = _format_flared_branch(
                    pts,
                    jpt,
                    stem_start,
                    ux,
                    uy,
                    elbow_adv,
                    raw_obstacles,
                )
                ebounds = _geometry.edge_bounds(
                    dot=dot,
                    arrowhead=head,
                    polyline=pts_final,
                    curves=(),
                )
                edges_by_port[m.id] = _base.RoutedEdge(
                    port_id=m.id,
                    owner_id=m.owner_id,
                    target_id=m.target_id,
                    is_active=m.is_active,
                    path_d=path_d,
                    dot=dot,
                    arrowhead=head,
                    polyline=pts_final,
                    curves=(),
                    bounds=ebounds,
                    trunk_id=trunk_id,
                )
                for idx in range(len(pts_final) - 1):
                    existing_records.append(
                        _RoutedSegmentRecord(
                            p1=pts_final[idx],
                            p2=pts_final[idx + 1],
                            target_id=plan.target_id,
                            target_tip=tip_pt,
                        )
                    )

        # Route remaining unjoined ports.
        for port in ordered_ports:
            if port.id in edges_by_port:
                continue
            meta = port_meta[port.id]
            dot = meta.dot
            stub_pt = _clear_stub_x(meta.stub, port.target_id, existing_records)
            approach_pt, tip_pt = port_arrival[port.id]
            exp_obs = _expanded_obstacles_for(all_boxes, stub_pt, approach_pt)

            mid_path = _try_fast_candidates(
                stub_pt,
                approach_pt,
                exp_obs,
                target_id=port.target_id,
                target_tip=tip_pt,
                existing=existing_records,
            )
            if mid_path is None:
                nodes, adj, s_idx, g_idx = build_visibility_graph(
                    stub_pt,
                    approach_pt,
                    exp_obs,
                    diagram_bounds=diag_bounds,
                )
                mid_path = solve_orthogonal_astar(
                    nodes,
                    adj,
                    s_idx,
                    g_idx,
                    target_id=port.target_id,
                    target_tip=tip_pt,
                    existing=existing_records,
                )
            if mid_path is None:
                mid_path = _try_fast_candidates(
                    stub_pt,
                    approach_pt,
                    exp_obs,
                    target_id=port.target_id,
                    target_tip=tip_pt,
                    existing=existing_records,
                    allow_crossings=True,
                )
            if mid_path is None:
                mid_path = _exterior_lane_fallback(
                    stub_pt,
                    approach_pt,
                    diag_bounds,
                    fallback_lane,
                )
                fallback_lane += 1

            full_pts = _geometry.simplify_polyline((dot, *mid_path, tip_pt))
            prev_pt = full_pts[-2]
            arrow = _geometry.make_arrowhead(prev_pt, tip_pt)
            dx = tip_pt.x - prev_pt.x
            dy = tip_pt.y - prev_pt.y
            seg_len = math.hypot(dx, dy)
            if seg_len > _geometry.ARROW_LENGTH * 0.6:
                shaft_end = measure.Point(
                    tip_pt.x - (dx / seg_len) * ARROW_RETRACT,
                    tip_pt.y - (dy / seg_len) * ARROW_RETRACT,
                )
                shaft_pts = (*full_pts[:-1], shaft_end)
            else:
                shaft_pts = full_pts

            path_d, _radius = _geometry.select_rounded_path(
                shaft_pts, raw_obstacles
            )
            ebounds = _geometry.edge_bounds(
                dot=dot,
                arrowhead=arrow,
                polyline=full_pts,
                curves=(),
            )
            edges_by_port[port.id] = _base.RoutedEdge(
                port_id=port.id,
                owner_id=port.owner_id,
                target_id=port.target_id,
                is_active=port.is_active,
                path_d=path_d,
                dot=dot,
                arrowhead=arrow,
                polyline=full_pts,
                curves=(),
                bounds=ebounds,
                trunk_id=None,
            )
            for idx in range(len(full_pts) - 1):
                existing_records.append(
                    _RoutedSegmentRecord(
                        p1=full_pts[idx],
                        p2=full_pts[idx + 1],
                        target_id=port.target_id,
                        target_tip=tip_pt,
                    )
                )

        ordered_edges = tuple(edges_by_port[p.id] for p in ordered_ports)
        return _base.RoutedDiagram(
            laid_out=diagram,
            edges=ordered_edges,
            trunks=tuple(routed_trunks),
        )


ORTHOGONAL_ROUTER = OrthogonalRouter()
_base.register_router(ORTHOGONAL_ROUTER, replace=True)
