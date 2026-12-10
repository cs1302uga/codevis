"""Curved cubic-Bezier connector router with obstacle lifting and loop lanes."""

import math
from collections.abc import Sequence

from pycodevis import layout, measure
from pycodevis.routing import _base, _geometry, _orthogonal

STUB_LEN = 10.0
LIFT_STEP = 18.0
MAX_LIFT_ITERS = 10


def _cubic_hits_obstacles(
    seg: _base.CubicSegment,
    obstacles: Sequence[measure.Rect],
    *,
    samples: int = 24,
) -> bool:
    """Test whether sampled points on ``seg`` enter any obstacle rectangle.

    Args:
        seg: Cubic Bezier segment to sample.
        obstacles: Obstacle rectangles to avoid.
        samples: Number of linear subdivisions.

    Returns:
        ``True`` if any sampled chord intersects an obstacle.
    """
    prev = _geometry.eval_cubic(seg, 0.0)
    for step in range(1, samples + 1):
        cur = _geometry.eval_cubic(seg, step / samples)
        if any(
            _geometry.segment_intersects_rect(prev, cur, obs)
            for obs in obstacles
        ):
            return True
        prev = cur
    return False


def _route_forward_cubic(
    stub_pt: measure.Point,
    tip_pt: measure.Point,
    obstacles: Sequence[measure.Rect],
) -> tuple[_base.CubicSegment, ...]:
    """Build a single cubic Bezier curve lifted clear of intermediate boxes.

    Args:
        stub_pt: Source exit coordinate.
        tip_pt: Target boundary tip coordinate.
        obstacles: Intermediate obstacle rectangles.

    Returns:
        Single-element tuple containing the routed ``CubicSegment``.
    """
    dx = max(24.0, (tip_pt.x - stub_pt.x) * 0.45)
    base = _base.CubicSegment(
        p0=stub_pt,
        p1=measure.Point(stub_pt.x + dx, stub_pt.y),
        p2=measure.Point(tip_pt.x - dx, tip_pt.y),
        p3=tip_pt,
    )
    if not _cubic_hits_obstacles(base, obstacles):
        return (base,)

    for i in range(1, MAX_LIFT_ITERS + 1):
        for sign in (-1.0, 1.0):
            shift = sign * i * LIFT_STEP
            cand = _base.CubicSegment(
                p0=stub_pt,
                p1=measure.Point(stub_pt.x + dx, stub_pt.y + shift),
                p2=measure.Point(tip_pt.x - dx, tip_pt.y + shift),
                p3=tip_pt,
            )
            if not _cubic_hits_obstacles(cand, obstacles):
                return (cand,)
    return (base,)


def _route_sweep_cubic(
    stub_pt: measure.Point,
    tip_pt: measure.Point,
    *,
    lane_y: float,
    right_x: float,
) -> tuple[_base.CubicSegment, ...]:
    """Build a two-segment smooth under-sweep curve for loops and back-edges.

    Args:
        stub_pt: Source exit coordinate.
        tip_pt: Target boundary tip coordinate.
        lane_y: Dedicated horizontal sweep lane Y coordinate.
        right_x: Rightmost control-point excursion X coordinate.

    Returns:
        Pair of chained ``CubicSegment``s.
    """
    mid = measure.Point((stub_pt.x + tip_pt.x) / 2.0, lane_y)
    seg1 = _base.CubicSegment(
        p0=stub_pt,
        p1=measure.Point(max(stub_pt.x + 28.0, right_x), stub_pt.y),
        p2=measure.Point(max(mid.x + 24.0, stub_pt.x), lane_y),
        p3=mid,
    )
    seg2 = _base.CubicSegment(
        p0=mid,
        p1=measure.Point(min(mid.x - 24.0, tip_pt.x - 28.0), lane_y),
        p2=measure.Point(tip_pt.x - 28.0, tip_pt.y),
        p3=tip_pt,
    )
    return (seg1, seg2)


def _format_curved_path(
    dot: measure.Point,
    stub_pt: measure.Point,
    curves: Sequence[_base.CubicSegment],
) -> str:
    """Serialize departure stub and chained cubic segments to SVG ``d``.

    Args:
        dot: Departure dot coordinate.
        stub_pt: Source exit stub coordinate.
        curves: Chained cubic Bezier segments.

    Returns:
        SVG path ``d`` string.
    """
    parts = [
        f"M {dot.x:.2f} {dot.y:.2f}",
        f"L {stub_pt.x:.2f} {stub_pt.y:.2f}",
    ]
    for seg in curves:
        parts.append(
            f"C {seg.p1.x:.2f} {seg.p1.y:.2f}, "
            f"{seg.p2.x:.2f} {seg.p2.y:.2f}, "
            f"{seg.p3.x:.2f} {seg.p3.y:.2f}"
        )
    return " ".join(parts)


class CurvedRouter:
    """Alternative cubic-Bezier spline router with loop sweep lanes."""

    @property
    def name(self) -> str:
        """Unique routing identifier."""
        return "curved"

    def route(self, diagram: layout.LaidOutDiagram) -> _base.RoutedDiagram:
        """Route all connectors using smooth cubic Bezier curves.

        Args:
            diagram: Positioned ``LaidOutDiagram``.

        Returns:
            ``RoutedDiagram`` with smooth curved connectors and exact bounds.
        """
        box_map = diagram.box_map()
        ordered_ports = _orthogonal._order_ports(diagram, box_map)
        if not ordered_ports:
            return _base.RoutedDiagram(laid_out=diagram, edges=())

        all_boxes = diagram.all_boxes()
        max_bottom = max(b.bounds.bottom for b in all_boxes)
        target_groups: dict[str, list[measure.PortSpec]] = {}
        for port in ordered_ports:
            target_groups.setdefault(port.target_id, []).append(port)

        routed_edges: list[_base.RoutedEdge] = []
        sweep_lane = 0

        for port in ordered_ports:
            owner = box_map[port.owner_id]
            target = box_map[port.target_id]
            is_self = port.owner_id == port.target_id

            dot = measure.Point(
                owner.x + port.local_anchor.x,
                owner.y + port.local_anchor.y,
            )
            src_box_right = owner.x + port.local_source_box.right
            stub_pt = measure.Point(
                max(owner.bounds.right, src_box_right) + STUB_LEN,
                dot.y,
            )

            group = target_groups[port.target_id]
            slot_idx = group.index(port)
            slot_count = len(group)
            body = target.body_bounds
            if slot_count == 1:
                tip_y = max(
                    body.top + 6.0,
                    min(body.bottom - 6.0, dot.y),
                )
                if body.height < 14.0:
                    tip_y = body.cy
            else:
                pad = min(6.0, body.height * 0.2)
                tip_y = (
                    body.top
                    + pad
                    + (body.height - 2.0 * pad)
                    * (slot_idx / max(1, slot_count - 1))
                )
            tip_pt = measure.Point(body.left, tip_y)

            intermediate_obs = [
                pb.bounds.expand(4.0)
                for pb in all_boxes
                if pb.box.id not in {port.owner_id, port.target_id}
            ]

            if not is_self and stub_pt.x < tip_pt.x - 10.0:
                curves = _route_forward_cubic(stub_pt, tip_pt, intermediate_obs)
            else:
                stride = (
                    _geometry.SHAFT_CLEARANCE + _geometry.STROKE_WIDTH + 6.0
                )
                lane_y = (
                    max_bottom + _geometry.EXTERIOR_MARGIN + sweep_lane * stride
                )
                right_x = max(owner.bounds.right, target.bounds.right) + 24.0
                sweep_lane += 1
                curves = _route_sweep_cubic(
                    stub_pt,
                    tip_pt,
                    lane_y=lane_y,
                    right_x=right_x,
                )

            last_seg = curves[-1]
            tangent_from = last_seg.p2
            if (
                math.hypot(tip_pt.x - tangent_from.x, tip_pt.y - tangent_from.y)
                < 1e-6
            ):
                tangent_from = last_seg.p1
            arrow = _geometry.make_arrowhead(tangent_from, tip_pt)
            path_d = _format_curved_path(dot, stub_pt, curves)
            ebounds = _geometry.edge_bounds(
                dot=dot,
                arrowhead=arrow,
                polyline=(dot, stub_pt),
                curves=curves,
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
                    polyline=(dot, stub_pt, tip_pt),
                    curves=curves,
                    bounds=ebounds,
                )
            )

        return _base.RoutedDiagram(
            laid_out=diagram,
            edges=tuple(routed_edges),
        )


CURVED_ROUTER = CurvedRouter()
_base.register_router(CURVED_ROUTER, replace=True)
