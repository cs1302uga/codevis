"""Orthogonal visibility-graph A* connector router with exterior fallback."""

import heapq
import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pycodevis import layout, measure
from pycodevis.routing import _base, _geometry

BEND_PENALTY = 18.0
SHAFT_PENALTY = 48.0
MAX_ASTAR_EXPANSIONS = 10_000
SOURCE_EXIT_GAP = 10.0
TARGET_APPROACH_GAP = 12.0


@dataclass(frozen=True)
class _RoutedSegmentRecord:
    """Previously routed shaft segment recorded for clearance checks."""

    p1: measure.Point
    p2: measure.Point
    target_id: str
    target_tip: measure.Point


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


def _choose_target_arrival(
    source_exit: measure.Point,
    target_box: layout.PlacedBox,
    *,
    is_self: bool,
    slot_index: int,
    slot_count: int,
) -> tuple[measure.Point, measure.Point]:
    """Select an unquantized boundary tip and perpendicular approach point.

    Args:
        source_exit: Point just outside the source value/owner box.
        target_box: Placed target heap box.
        is_self: ``True`` when owner and target are the same heap box.
        slot_index: Arrival slot index among edges sharing the same side.
        slot_count: Total edges arriving on that side.

    Returns:
        Tuple ``(approach_pt, tip_pt)`` where ``tip_pt`` sits strictly on
        ``target_box.body_bounds``.
    """
    body = target_box.body_bounds
    frac = (slot_index + 1) / (slot_count + 1)
    if is_self:
        # Loop cleanly to the left edge of the object body.
        tip_y = body.top + body.height * frac
        tip = measure.Point(body.left, tip_y)
        approach = measure.Point(
            min(target_box.bounds.left, body.left) - TARGET_APPROACH_GAP,
            tip_y,
        )
        return (approach, tip)

    if source_exit.x <= body.left - 4.0:
        # Target is to the right of source: approach left boundary.
        if slot_count == 1:
            tip_y = max(
                body.top + 6.0,
                min(body.bottom - 6.0, source_exit.y),
            )
            if body.height < 14.0:
                tip_y = body.cy
        else:
            pad = min(6.0, body.height * 0.2)
            tip_y = (
                body.top
                + pad
                + (body.height - 2.0 * pad)
                * (slot_index / max(1, slot_count - 1))
            )
        tip = measure.Point(body.left, tip_y)
        approach = measure.Point(
            min(target_box.bounds.left, body.left) - TARGET_APPROACH_GAP,
            tip_y,
        )
        return (approach, tip)

    if source_exit.y < target_box.bounds.top:
        # Source is above target: approach top of body (above header if needed
        # we still land on body_bounds.left or bottom to avoid crossing header).
        tip_y = body.top + body.height * frac
        tip = measure.Point(body.left, tip_y)
        approach = measure.Point(
            min(target_box.bounds.left, body.left) - TARGET_APPROACH_GAP,
            tip_y,
        )
        return (approach, tip)

    # Target is left of or aligned below source: arrive on bottom or left edge.
    if source_exit.x >= body.right + 4.0:
        pad = min(6.0, body.width * 0.2)
        if slot_count == 1:
            tip_x = body.cx
        else:
            tip_x = (
                body.left
                + pad
                + (body.width - 2.0 * pad)
                * (slot_index / max(1, slot_count - 1))
            )
        tip = measure.Point(tip_x, body.bottom)
        approach = measure.Point(
            tip_x,
            max(target_box.bounds.bottom, body.bottom) + TARGET_APPROACH_GAP,
        )
        return (approach, tip)

    tip_y = body.top + body.height * frac
    tip = measure.Point(body.left, tip_y)
    approach = measure.Point(
        min(target_box.bounds.left, body.left) - TARGET_APPROACH_GAP,
        tip_y,
    )
    return (approach, tip)


def _segment_hits_any(
    p1: measure.Point,
    p2: measure.Point,
    obstacles: Sequence[measure.Rect],
) -> bool:
    """Return whether segment ``p1->p2`` intersects any obstacle rect."""
    return any(
        _geometry.segment_intersects_rect(p1, p2, obs) for obs in obstacles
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
) -> tuple[measure.Point, ...] | None:
    """Evaluate 0-bend, 1-bend, and dogleg 2-bend orthogonal candidates.

    Args:
        stub_pt: Unquantized point just outside the source box.
        approach_pt: Unquantized point just outside the target arrival side.
        obstacles: Expanded obstacle rectangles.
        target_id: Destination heap box ID.
        target_tip: Destination boundary tip.
        existing: Previously routed segment records.

    Returns:
        Clear polyline from ``stub_pt`` to ``approach_pt``, or ``None``.
    """
    candidates: list[tuple[measure.Point, ...]] = []
    if abs(stub_pt.y - approach_pt.y) <= 1e-6:
        candidates.append((stub_pt, approach_pt))
    else:
        # 1-bend L candidates.
        candidates.extend((
            (stub_pt, measure.Point(approach_pt.x, stub_pt.y), approach_pt),
            (stub_pt, measure.Point(stub_pt.x, approach_pt.y), approach_pt),
        ))
        # 2-bend doglegs across horizontal and vertical mid-channels.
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
        for dy in (0.0, -12.0, 12.0):
            cy = mid_y + dy
            candidates.append((
                stub_pt,
                measure.Point(stub_pt.x, cy),
                measure.Point(approach_pt.x, cy),
                approach_pt,
            ))

    for cand in candidates:
        simp = _geometry.simplify_polyline(cand)
        if _polyline_clear(
            simp,
            obstacles,
            target_id=target_id,
            target_tip=target_tip,
            existing=existing,
            check_shafts=True,
        ):
            return simp
    return None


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

    # Connect adjacent collinear nodes horizontally if obstacle-free.
    for row_items in grid_rows.values():
        for pos in range(len(row_items) - 1):
            _, u = row_items[pos]
            _, v = row_items[pos + 1]
            pu, pv = nodes[u], nodes[v]
            if not _segment_hits_any(pu, pv, obstacles):
                _add_edge(u, v, abs(pv.x - pu.x), 0, 1)

    # Connect adjacent collinear nodes vertically if obstacle-free.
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
    max_expansions: int = MAX_ASTAR_EXPANSIONS,
    target_id: str = "",
    target_tip: measure.Point | None = None,
    existing: Sequence[_RoutedSegmentRecord] = (),
) -> tuple[measure.Point, ...] | None:
    """Solve shortest-cost bend-penalized path on a visibility graph with A*.

    State is ``(node_idx, incoming_dir)`` where ``incoming_dir == -1`` at start.
    The priority queue stores ``(f_score, tie_counter, state)`` so no non-orderable
    payload is ever compared in ``heapq``.

    Args:
        nodes: Graph node coordinates.
        adj: Adjacency map ``u -> [(v, length, direction)]``.
        start_idx: Starting node index.
        goal_idx: Destination node index.
        bend_penalty: Fixed additive cost for each 90-degree direction change.
        max_expansions: Hard cap on popped states before returning ``None``.
        target_id: Target box ID for alias corridor exception.
        target_tip: Target boundary tip for alias corridor exception.
        existing: Previously routed shafts for clearance penalties.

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
            if existing and _segment_conflicts_with_shafts(
                nodes[u],
                nodes[v],
                target_id=target_id,
                target_tip=tip,
                existing=existing,
            ):
                shaft_cost = SHAFT_PENALTY

            cand_g = cur_g + length + turn_cost + shaft_cost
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


class OrthogonalRouter:
    """Default orthogonal connector router with visibility-graph A*."""

    @property
    def name(self) -> str:
        """Unique routing identifier."""
        return "orthogonal"

    def route(self, diagram: layout.LaidOutDiagram) -> _base.RoutedDiagram:
        """Route all connectors using orthogonal segments and rounded corners.

        Args:
            diagram: Positioned ``LaidOutDiagram``.

        Returns:
            ``RoutedDiagram`` with obstacle-avoiding orthogonal paths.
        """
        box_map = diagram.box_map()
        ordered_ports = _order_ports(diagram, box_map)
        if not ordered_ports:
            return _base.RoutedDiagram(laid_out=diagram, edges=())

        all_boxes = diagram.all_boxes()
        diag_bounds = measure.Rect(
            x=min(b.bounds.left for b in all_boxes),
            y=min(b.bounds.top for b in all_boxes),
            width=max(b.bounds.right for b in all_boxes)
            - min(b.bounds.left for b in all_boxes),
            height=max(b.bounds.bottom for b in all_boxes)
            - min(b.bounds.top for b in all_boxes),
        )

        # Group ports by target box to distribute arrival points evenly.
        target_groups: dict[str, list[measure.PortSpec]] = {}
        for port in ordered_ports:
            target_groups.setdefault(port.target_id, []).append(port)

        existing_records: list[_RoutedSegmentRecord] = []
        routed_edges: list[_base.RoutedEdge] = []
        fallback_lane = 0

        for port in ordered_ports:
            owner = box_map[port.owner_id]
            target = box_map[port.target_id]
            is_self = port.owner_id == port.target_id

            dot = measure.Point(
                owner.x + port.local_anchor.x,
                owner.y + port.local_anchor.y,
            )
            src_box_right = owner.x + port.local_source_box.right
            exit_x = max(owner.bounds.right, src_box_right) + SOURCE_EXIT_GAP
            stub_pt = measure.Point(exit_x, dot.y)

            group = target_groups[port.target_id]
            slot_idx = group.index(port)
            approach_pt, tip_pt = _choose_target_arrival(
                stub_pt,
                target,
                is_self=is_self,
                slot_index=slot_idx,
                slot_count=len(group),
            )

            # Build obstacle list: every placed box expanded by OBSTACLE_PAD,
            # keeping stub_pt and approach_pt strictly outside.
            expanded_obstacles: list[measure.Rect] = []
            raw_obstacles: list[measure.Rect] = []
            for pb in all_boxes:
                raw_obstacles.append(pb.bounds)
                exp = pb.bounds.expand(_geometry.OBSTACLE_PAD)
                if not _geometry.point_in_rect(
                    stub_pt, exp
                ) and not _geometry.point_in_rect(approach_pt, exp):
                    expanded_obstacles.append(exp)
                else:
                    expanded_obstacles.append(pb.bounds)

            mid_path = _try_fast_candidates(
                stub_pt,
                approach_pt,
                expanded_obstacles,
                target_id=port.target_id,
                target_tip=tip_pt,
                existing=existing_records,
            )
            if mid_path is None:
                nodes, adj, s_idx, g_idx = build_visibility_graph(
                    stub_pt,
                    approach_pt,
                    expanded_obstacles,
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
                mid_path = _exterior_lane_fallback(
                    stub_pt,
                    approach_pt,
                    diag_bounds,
                    fallback_lane,
                )
                fallback_lane += 1

            full_pts = _geometry.simplify_polyline((dot, *mid_path, tip_pt))
            # Shorten shaft endpoint slightly so stroke does not protrude past
            # the triangular arrowhead tip.
            prev_pt = full_pts[-2]
            arrow = _geometry.make_arrowhead(prev_pt, tip_pt)
            dx = tip_pt.x - prev_pt.x
            dy = tip_pt.y - prev_pt.y
            seg_len = math.hypot(dx, dy)
            if seg_len > _geometry.ARROW_LENGTH * 0.6:
                retract = _geometry.ARROW_LENGTH * 0.55
                shaft_end = measure.Point(
                    tip_pt.x - (dx / seg_len) * retract,
                    tip_pt.y - (dy / seg_len) * retract,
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

            routed_edges.append(
                _base.RoutedEdge(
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
                )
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

        return _base.RoutedDiagram(
            laid_out=diagram,
            edges=tuple(routed_edges),
        )


ORTHOGONAL_ROUTER = OrthogonalRouter()
_base.register_router(ORTHOGONAL_ROUTER, replace=True)
