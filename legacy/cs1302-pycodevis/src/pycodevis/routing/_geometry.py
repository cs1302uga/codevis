"""Exact geometric helpers for orthogonal and curved connector routing."""

import math
from collections.abc import Sequence

from pycodevis import measure
from pycodevis.routing import _base

ARROW_LENGTH = 6.0
ARROW_HALF_WIDTH = 3.0
DOT_RADIUS = 2.5
SHAFT_CLEARANCE = 6.0
STROKE_WIDTH = 1.5
OBSTACLE_PAD = 6.0
EXTERIOR_MARGIN = 14.0
ALIAS_CORRIDOR_PX = 16.0
PARALLEL_ANGLE_RAD = math.radians(30.0)
GRID_QUANT_SCALE = 1024.0
CORNER_RADIUS_STEPS = (12.0, 6.0, 0.0)


def quantize_coord(val: float) -> float:
    """Quantize an interior grid coordinate to ``1/1024 px`` for deduplication.

    Args:
        val: Raw coordinate value.

    Returns:
        Quantized coordinate value.
    """
    return round(val * GRID_QUANT_SCALE) / GRID_QUANT_SCALE


def make_arrowhead(
    from_pt: measure.Point,
    tip: measure.Point,
    *,
    length: float = ARROW_LENGTH,
    half_width: float = ARROW_HALF_WIDTH,
) -> _base.ArrowHead:
    """Build a triangular arrowhead pointing from ``from_pt`` to ``tip``.

    Args:
        from_pt: Upstream point defining approach direction.
        tip: Tip vertex resting on the target box boundary.
        length: Arrowhead length along the approach axis.
        half_width: Half-width of the triangle base.

    Returns:
        ``ArrowHead`` triangle geometry.
    """
    dx = tip.x - from_pt.x
    dy = tip.y - from_pt.y
    dist = math.hypot(dx, dy)
    if dist < 1e-9:
        ux, uy = 1.0, 0.0
    else:
        ux, uy = dx / dist, dy / dist
    bx = tip.x - ux * length
    by = tip.y - uy * length
    px, py = -uy * half_width, ux * half_width
    return _base.ArrowHead(
        tip=tip,
        base_left=measure.Point(bx + px, by + py),
        base_right=measure.Point(bx - px, by - py),
    )


def _cubic_axis_extrema(
    p0: float, p1: float, p2: float, p3: float
) -> list[float]:
    """Compute critical values of a 1D cubic Bezier for ``t in [0, 1]``.

    Args:
        p0: Start coordinate.
        p1: First control coordinate.
        p2: Second control coordinate.
        p3: End coordinate.

    Returns:
        List containing endpoints and values at any interior roots of
        ``B'(t) = 0``.
    """
    vals = [p0, p3]
    a = -3.0 * p0 + 9.0 * p1 - 9.0 * p2 + 3.0 * p3
    b = 6.0 * p0 - 12.0 * p1 + 6.0 * p2
    c = 3.0 * (p1 - p0)

    roots: list[float] = []
    if abs(a) < 1e-12:
        if abs(b) > 1e-12:
            roots.append(-c / b)
    else:
        disc = b * b - 4.0 * a * c
        if disc >= 0.0:
            sq = math.sqrt(disc)
            roots.extend(((-b + sq) / (2.0 * a), (-b - sq) / (2.0 * a)))

    for t in roots:
        if 0.0 < t < 1.0:
            mt = 1.0 - t
            val = (
                mt * mt * mt * p0
                + 3.0 * mt * mt * t * p1
                + 3.0 * mt * t * t * p2
                + t * t * t * p3
            )
            vals.append(val)
    return vals


def cubic_bounds(seg: _base.CubicSegment) -> measure.Rect:
    """Compute the exact axis-aligned bounding box of a cubic Bezier segment.

    Args:
        seg: Cubic Bezier segment.

    Returns:
        Exact enclosing ``Rect`` solving ``B'(t) = 0`` independently in X and Y.
    """
    xs = _cubic_axis_extrema(seg.p0.x, seg.p1.x, seg.p2.x, seg.p3.x)
    ys = _cubic_axis_extrema(seg.p0.y, seg.p1.y, seg.p2.y, seg.p3.y)
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    return measure.Rect(min_x, min_y, max_x - min_x, max_y - min_y)


def eval_cubic(seg: _base.CubicSegment, t: float) -> measure.Point:
    """Evaluate a cubic Bezier segment at parameter ``t``.

    Args:
        seg: Cubic Bezier segment.
        t: Curve parameter in ``[0, 1]``.

    Returns:
        Evaluated 2D ``Point``.
    """
    mt = 1.0 - t
    mt2 = mt * mt
    t2 = t * t
    x = (
        mt2 * mt * seg.p0.x
        + 3.0 * mt2 * t * seg.p1.x
        + 3.0 * mt * t2 * seg.p2.x
        + t2 * t * seg.p3.x
    )
    y = (
        mt2 * mt * seg.p0.y
        + 3.0 * mt2 * t * seg.p1.y
        + 3.0 * mt * t2 * seg.p2.y
        + t2 * t * seg.p3.y
    )
    return measure.Point(x, y)


def edge_bounds(
    *,
    dot: measure.Point,
    arrowhead: _base.ArrowHead | None,
    polyline: Sequence[measure.Point],
    curves: Sequence[_base.CubicSegment],
    stroke_pad: float = STROKE_WIDTH,
) -> measure.Rect:
    """Compute the union bounding box of a routed edge's or trunk's geometry.

    Args:
        dot: Source departure dot or trunk anchor coordinate.
        arrowhead: Optional terminal arrowhead triangle.
        polyline: Polyline vertices (may be empty if purely cubic).
        curves: Cubic Bezier segments (may be empty if orthogonal).
        stroke_pad: Extra half-stroke/dot margin in pixels.

    Returns:
        Tight ``Rect`` enclosing every primitive of the routed edge or trunk.
    """
    rects: list[measure.Rect] = [
        measure.Rect(
            dot.x - DOT_RADIUS,
            dot.y - DOT_RADIUS,
            2.0 * DOT_RADIUS,
            2.0 * DOT_RADIUS,
        ),
    ]
    if arrowhead is not None:
        rects.append(arrowhead.bounds())
    if polyline:
        xs = [p.x for p in polyline]
        ys = [p.y for p in polyline]
        rects.append(
            measure.Rect(
                min(xs) - stroke_pad,
                min(ys) - stroke_pad,
                max(xs) - min(xs) + 2.0 * stroke_pad,
                max(ys) - min(ys) + 2.0 * stroke_pad,
            )
        )
    for seg in curves:
        rects.append(cubic_bounds(seg).expand(stroke_pad))

    min_x = min(r.left for r in rects)
    min_y = min(r.top for r in rects)
    max_x = max(r.right for r in rects)
    max_y = max(r.bottom for r in rects)
    return measure.Rect(min_x, min_y, max_x - min_x, max_y - min_y)


def segment_intersects_rect(
    p1: measure.Point,
    p2: measure.Point,
    rect: measure.Rect,
    *,
    eps: float = 1e-6,
) -> bool:
    """Test whether line segment ``p1->p2`` enters the interior of ``rect``.

    Uses Liang-Barsky parametric clipping so both orthogonal and diagonal
    segments are handled accurately.

    Args:
        p1: Segment start point.
        p2: Segment end point.
        rect: Axis-aligned obstacle rectangle.
        eps: Boundary inset tolerance; touching the boundary outside ``eps``
            does not count as an intersection.

    Returns:
        ``True`` if the segment passes through ``rect``'s interior.
    """
    left = rect.x + eps
    right = rect.x + rect.width - eps
    top = rect.y + eps
    bottom = rect.y + rect.height - eps
    if left >= right or top >= bottom:
        return False

    dx = p2.x - p1.x
    dy = p2.y - p1.y
    adx = abs(dx)
    ady = abs(dy)
    # Guard band around boundaries so ULP-borderline cases execute exact
    # Liang-Barsky division semantics identically to the general path.
    guard = 1e-9
    if ady < 1e-12:
        if adx < 1e-12:
            return left <= p1.x <= right and top <= p1.y <= bottom
        if p1.y < top or p1.y > bottom:
            return False
        lo_x, hi_x = (p1.x, p2.x) if dx > 0.0 else (p2.x, p1.x)
        if hi_x < left - guard or lo_x > right + guard:
            return False
        if hi_x > left + guard and lo_x < right - guard:
            return True
    elif adx < 1e-12:
        if p1.x < left or p1.x > right:
            return False
        lo_y, hi_y = (p1.y, p2.y) if dy > 0.0 else (p2.y, p1.y)
        if hi_y < top - guard or lo_y > bottom + guard:
            return False
        if hi_y > top + guard and lo_y < bottom - guard:
            return True

    t0 = 0.0
    t1 = 1.0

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


def point_in_rect(
    pt: measure.Point,
    rect: measure.Rect,
    *,
    eps: float = 1e-6,
) -> bool:
    """Return whether ``pt`` lies strictly inside ``rect``.

    Args:
        pt: Query point.
        rect: Target rectangle.
        eps: Boundary inset tolerance.

    Returns:
        ``True`` if ``pt`` is inside ``rect``.
    """
    return (
        rect.x + eps < pt.x < rect.x + rect.width - eps
        and rect.y + eps < pt.y < rect.y + rect.height - eps
    )


def point_to_segment_distance(
    pt: measure.Point,
    a: measure.Point,
    b: measure.Point,
) -> float:
    """Compute Euclidean distance from ``pt`` to finite segment ``a->b``.

    Args:
        pt: Query point.
        a: Segment start.
        b: Segment end.

    Returns:
        Minimum Euclidean distance in SVG user units.
    """
    dx = b.x - a.x
    dy = b.y - a.y
    len_sq = dx * dx + dy * dy
    if len_sq < 1e-12:
        return math.hypot(pt.x - a.x, pt.y - a.y)
    t = max(0.0, min(1.0, ((pt.x - a.x) * dx + (pt.y - a.y) * dy) / len_sq))
    proj_x = a.x + t * dx
    proj_y = a.y + t * dy
    return math.hypot(pt.x - proj_x, pt.y - proj_y)


def _orient(p: measure.Point, q: measure.Point, r: measure.Point) -> float:
    """Return 2D cross product orientation of ordered triple ``(p, q, r)``."""
    return (q.x - p.x) * (r.y - p.y) - (q.y - p.y) * (r.x - p.x)


def _on_seg(p: measure.Point, q: measure.Point, r: measure.Point) -> bool:
    """Return whether collinear point ``q`` lies within segment ``p->r``."""
    return (
        min(p.x, r.x) - 1e-9 <= q.x <= max(p.x, r.x) + 1e-9
        and min(p.y, r.y) - 1e-9 <= q.y <= max(p.y, r.y) + 1e-9
    )


def _segments_intersect(
    a1: measure.Point,
    a2: measure.Point,
    b1: measure.Point,
    b2: measure.Point,
) -> bool:
    """Return whether two closed 2D segments intersect."""
    o1 = _orient(a1, a2, b1)
    o2 = _orient(a1, a2, b2)
    o3 = _orient(b1, b2, a1)
    o4 = _orient(b1, b2, a2)
    if ((o1 > 1e-9 and o2 < -1e-9) or (o1 < -1e-9 and o2 > 1e-9)) and (
        (o3 > 1e-9 and o4 < -1e-9) or (o3 < -1e-9 and o4 > 1e-9)
    ):
        return True
    if abs(o1) <= 1e-9 and _on_seg(a1, b1, a2):
        return True
    if abs(o2) <= 1e-9 and _on_seg(a1, b2, a2):
        return True
    if abs(o3) <= 1e-9 and _on_seg(b1, a1, b2):
        return True
    return abs(o4) <= 1e-9 and _on_seg(b1, a2, b2)


def segment_to_segment_distance(
    a1: measure.Point,
    a2: measure.Point,
    b1: measure.Point,
    b2: measure.Point,
) -> float:
    """Compute minimum Euclidean distance between two line segments.

    Args:
        a1: First segment start.
        a2: First segment end.
        b1: Second segment start.
        b2: Second segment end.

    Returns:
        ``0.0`` if segments intersect, otherwise the minimum endpoint-to-segment
        distance.
    """
    if _segments_intersect(a1, a2, b1, b2):
        return 0.0
    return min(
        point_to_segment_distance(a1, b1, b2),
        point_to_segment_distance(a2, b1, b2),
        point_to_segment_distance(b1, a1, a2),
        point_to_segment_distance(b2, a1, a2),
    )


def segments_are_near_parallel(
    a1: measure.Point,
    a2: measure.Point,
    b1: measure.Point,
    b2: measure.Point,
    *,
    max_angle_rad: float = PARALLEL_ANGLE_RAD,
) -> bool:
    """Return whether two segments are oriented within ``max_angle_rad``.

    Args:
        a1: First segment start.
        a2: First segment end.
        b1: Second segment start.
        b2: Second segment end.
        max_angle_rad: Angular threshold in radians (default 30 degrees).

    Returns:
        ``True`` if both segments have positive length and their undirected
        angle is strictly less than ``max_angle_rad``.
    """
    ax, ay = a2.x - a1.x, a2.y - a1.y
    bx, by = b2.x - b1.x, b2.y - b1.y
    a_h = not ay
    a_v = not ax
    b_h = not by
    b_v = not bx
    if (a_h or a_v) and (b_h or b_v) and 0.0 < max_angle_rad <= math.pi / 2.0:
        la = abs(ax) if a_h else abs(ay)
        lb = abs(bx) if b_h else abs(by)
        if la < 1e-6 or lb < 1e-6:
            return False
        return (a_h and b_h) or (a_v and b_v)
    la = math.hypot(ax, ay)
    lb = math.hypot(bx, by)
    if la < 1e-6 or lb < 1e-6:
        return False
    cos_val = abs(ax * bx + ay * by) / (la * lb)
    cos_val = min(1.0, max(0.0, cos_val))
    return math.acos(cos_val) < max_angle_rad


def simplify_polyline(
    points: Sequence[measure.Point],
) -> tuple[measure.Point, ...]:
    """Remove duplicate and strictly collinear intermediate polyline points.

    Args:
        points: Raw sequence of polyline vertices.

    Returns:
        Simplified tuple of vertices.
    """
    deduped: list[measure.Point] = []
    for pt in points:
        if (
            not deduped
            or math.hypot(pt.x - deduped[-1].x, pt.y - deduped[-1].y) > 1e-6
        ):
            deduped.append(pt)
    if len(deduped) <= 2:
        return tuple(deduped)

    out: list[measure.Point] = [deduped[0]]
    for idx in range(1, len(deduped) - 1):
        prev_pt = out[-1]
        cur_pt = deduped[idx]
        next_pt = deduped[idx + 1]
        cross = (cur_pt.x - prev_pt.x) * (next_pt.y - cur_pt.y) - (
            cur_pt.y - prev_pt.y
        ) * (next_pt.x - cur_pt.x)
        if abs(cross) > 1e-6:
            out.append(cur_pt)
    out.append(deduped[-1])
    return tuple(out)


def round_orthogonal_path(
    points: Sequence[measure.Point],
    radius: float,
) -> tuple[str, tuple[tuple[measure.Point, measure.Point, measure.Point], ...]]:
    """Build an SVG path with clamped quadratic ``Q`` corner rounding.

    Args:
        points: Simplified polyline vertices (at least 2).
        radius: Desired corner radius in SVG user units (``0.0`` disables
            rounding).

    Returns:
        Tuple ``(path_d, corner_triples)`` where each triple is
        ``(entry_pt, corner_pt, exit_pt)`` for obstacle clearance checks.
    """
    if not points:
        return ("", ())
    if len(points) == 1:
        return (f"M {points[0].x:.2f} {points[0].y:.2f}", ())

    cmds = [f"M {points[0].x:.2f} {points[0].y:.2f}"]
    corners: list[tuple[measure.Point, measure.Point, measure.Point]] = []

    if radius <= 1e-6 or len(points) == 2:
        for pt in points[1:]:
            cmds.append(f"L {pt.x:.2f} {pt.y:.2f}")
        return (" ".join(cmds), ())

    for idx in range(1, len(points) - 1):
        p_prev = points[idx - 1]
        p_curr = points[idx]
        p_next = points[idx + 1]
        d1 = math.hypot(p_curr.x - p_prev.x, p_curr.y - p_prev.y)
        d2 = math.hypot(p_next.x - p_curr.x, p_next.y - p_curr.y)
        r = min(radius, d1 / 2.0, d2 / 2.0)
        if r <= 1e-6:
            cmds.append(f"L {p_curr.x:.2f} {p_curr.y:.2f}")
            continue
        u1x = (p_curr.x - p_prev.x) / d1
        u1y = (p_curr.y - p_prev.y) / d1
        u2x = (p_next.x - p_curr.x) / d2
        u2y = (p_next.y - p_curr.y) / d2
        entry = measure.Point(p_curr.x - u1x * r, p_curr.y - u1y * r)
        exit_pt = measure.Point(p_curr.x + u2x * r, p_curr.y + u2y * r)
        corners.append((entry, p_curr, exit_pt))
        cmds.extend((
            f"L {entry.x:.2f} {entry.y:.2f}",
            f"Q {p_curr.x:.2f} {p_curr.y:.2f} {exit_pt.x:.2f} {exit_pt.y:.2f}",
        ))

    last = points[-1]
    cmds.append(f"L {last.x:.2f} {last.y:.2f}")
    return (" ".join(cmds), tuple(corners))


def select_rounded_path(
    points: Sequence[measure.Point],
    obstacles: Sequence[measure.Rect],
) -> tuple[str, float]:
    """Select the largest corner radius in ``[12, 6, 0]`` clear of obstacles.

    Args:
        points: Simplified orthogonal polyline vertices.
        obstacles: Unpadded obstacle bounding rectangles.

    Returns:
        Tuple ``(path_d, chosen_radius)``.
    """
    for radius in CORNER_RADIUS_STEPS:
        path_d, corners = round_orthogonal_path(points, radius)
        if radius <= 1e-6:
            return (path_d, 0.0)
        clear = True
        for entry, ctrl, exit_pt in corners:
            # Sample quadratic curve midpoint and quarter points.
            for t in (0.25, 0.5, 0.75):
                mt = 1.0 - t
                sx = (
                    mt * mt * entry.x
                    + 2.0 * mt * t * ctrl.x
                    + t * t * exit_pt.x
                )
                sy = (
                    mt * mt * entry.y
                    + 2.0 * mt * t * ctrl.y
                    + t * t * exit_pt.y
                )
                sample = measure.Point(sx, sy)
                if any(point_in_rect(sample, obs) for obs in obstacles):
                    clear = False
                    break
            if not clear:
                break
        if clear:
            return (path_d, radius)
    path_d, _ = round_orthogonal_path(points, 0.0)
    return (path_d, 0.0)
