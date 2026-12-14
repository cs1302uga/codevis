"""Curved cubic-Bezier connector router with activity-split bundled stems."""

from collections.abc import Sequence
from dataclasses import dataclass

from pycodevis import layout, measure
from pycodevis.routing import _base, _geometry, _orthogonal

STUB_LEN = 10.0
LIFT_STEP = 18.0
MAX_LIFT_ITERS = 10
JUNCTION_OFFSET = 14.0
MIN_CORRIDOR_PX = 20.0
SELF_LOOP_DROP = 12.0
ARROW_RETRACT = _geometry.ARROW_LENGTH * 0.55


@dataclass(frozen=True)
class _CommittedSweep:
    """Sampled geometry of a committed sweep used for crossing avoidance."""

    target_id: str
    segments: tuple[tuple[measure.Point, measure.Point], ...]
    max_x: float
    min_y: float
    max_y: float


def _segment_hits_any(
    p0: measure.Point,
    p1: measure.Point,
    rects: Sequence[measure.Rect],
) -> bool:
    """Return whether line segment ``p0->p1`` enters any rectangle.

    Args:
        p0: Segment start.
        p1: Segment end.
        rects: Obstacle rectangles.

    Returns:
        ``True`` if ``p0->p1`` intersects any rectangle interior.
    """
    return any(_geometry.segment_intersects_rect(p0, p1, r) for r in rects)


def _cubic_hits_any(
    seg: _base.CubicSegment,
    rects: Sequence[measure.Rect],
    *,
    t_start: float = 0.0,
    t_end: float = 1.0,
    samples: int = 28,
) -> bool:
    """Return whether sampled chords of ``seg`` intersect any rectangle.

    Args:
        seg: Cubic Bezier segment to sample.
        rects: Obstacle rectangles to avoid.
        t_start: Starting parameter in ``[0, 1]``.
        t_end: Ending parameter in ``[0, 1]``.
        samples: Number of linear subdivisions.

    Returns:
        ``True`` if any sampled chord enters an obstacle.
    """
    prev = _geometry.eval_cubic(seg, t_start)
    for step in range(1, samples + 1):
        t = t_start + (t_end - t_start) * (step / samples)
        cur = _geometry.eval_cubic(seg, t)
        if _segment_hits_any(prev, cur, rects):
            return True
        prev = cur
    return False


def _route_forward_horizontal(
    stub_pt: measure.Point,
    end_pt: measure.Point,
    obstacles: Sequence[measure.Rect],
) -> tuple[_base.CubicSegment, ...]:
    """Build a horizontal-tangent cubic lifted clear of intermediate boxes.

    Uses a steep-branch arrival handle cap to prevent high-fan-in neck bunching
    while preserving strict G1/C1 horizontal arrival tangency at ``end_pt``.

    Args:
        stub_pt: Source exit coordinate.
        end_pt: Destination junction or retracted tip coordinate.
        obstacles: Intermediate obstacle rectangles.

    Returns:
        Single-element tuple containing the routed ``CubicSegment``.
    """
    span_x = max(1.0, end_pt.x - stub_pt.x)
    dx_out = min(max(12.0, span_x * 0.46), span_x * 0.62)
    steepness = min(1.0, abs(stub_pt.y - end_pt.y) / span_x)
    dx_in = min(dx_out, max(10.0, span_x * (0.46 - 0.14 * steepness)))
    base = _base.CubicSegment(
        p0=stub_pt,
        p1=measure.Point(stub_pt.x + dx_out, stub_pt.y),
        p2=measure.Point(end_pt.x - dx_in, end_pt.y),
        p3=end_pt,
    )
    if not _cubic_hits_any(base, obstacles):
        return (base,)

    for i in range(1, MAX_LIFT_ITERS + 1):
        for sign in (-1.0, 1.0):
            cand = _base.CubicSegment(
                p0=stub_pt,
                p1=measure.Point(
                    stub_pt.x + dx_out, stub_pt.y + sign * i * LIFT_STEP
                ),
                p2=measure.Point(end_pt.x - dx_in, end_pt.y),
                p3=end_pt,
            )
            if not _cubic_hits_any(cand, obstacles):
                return (cand,)
    return (base,)


def _compute_gutter_rise(
    end_pt: measure.Point,
    target: layout.PlacedBox,
    all_boxes: Sequence[layout.PlacedBox],
    lane_y: float,
    *,
    gutter_stagger: float = 0.0,
) -> tuple[float, _base.CubicSegment]:
    """Compute left-gutter entry X and rise cubic from ``lane_y`` to ``end_pt``.

    Args:
        end_pt: Arrival junction or retracted tip coordinate.
        target: Placed target heap box.
        all_boxes: All placed boxes in the diagram.
        lane_y: Horizontal sweep lane Y coordinate.
        gutter_stagger: Optional leftward gutter offset in pixels.

    Returns:
        Tuple ``(gutter_entry_x, rise_cubic)``.
    """
    y_min = min(end_pt.y, lane_y) - 3.0
    y_max = max(end_pt.y, lane_y) + 3.0

    left_blockers = [
        pb.bounds.right
        for pb in all_boxes
        if pb.bounds.right <= target.body_bounds.left - 4.0
        and pb.bounds.bottom >= y_min
        and pb.bounds.top <= y_max
    ]
    gutter_left = max(left_blockers) + 6.0 if left_blockers else end_pt.x - 40.0

    col_blockers = [
        pb.bounds.left
        for pb in all_boxes
        if pb.box.id != target.box.id
        and pb.bounds.left >= gutter_left - 2.0
        and pb.bounds.left < target.body_bounds.left + 8.0
        and pb.bounds.bottom >= y_min
        and pb.bounds.top <= y_max
    ]
    gutter_right = min([
        end_pt.x,
        *(bl - JUNCTION_OFFSET - 4.0 for bl in col_blockers),
    ])
    if gutter_right < gutter_left + 10.0:
        gutter_right = min([end_pt.x, *(bl - 4.0 for bl in col_blockers)])
    if gutter_right < gutter_left + 8.0:
        gutter_right = end_pt.x

    avail = gutter_right - gutter_left
    rise_x = max(
        gutter_left + 2.0,
        min(gutter_right - 6.0, end_pt.x - 16.0 - gutter_stagger),
    )
    if avail < 12.0:
        rise_x = gutter_left + max(2.0, avail * 0.3)

    gutter_entry_x = min(
        gutter_right, rise_x + min(12.0, max(5.0, avail * 0.35))
    )
    if gutter_entry_x <= rise_x + 2.0:
        gutter_entry_x = rise_x + 4.0

    glide_end = measure.Point(gutter_entry_x, lane_y)
    seg_rise = _base.CubicSegment(
        p0=glide_end,
        p1=measure.Point(rise_x, lane_y),
        p2=measure.Point(rise_x, end_pt.y),
        p3=end_pt,
    )
    return (gutter_entry_x, seg_rise)


def _route_uturn_to_corridor(
    stub_pt: measure.Point,
    corridor_x: float,
    lane_y: float,
) -> _base.CubicSegment:
    """Build a horizontal-right to horizontal-left U-turn into ``lane_y``.

    Args:
        stub_pt: Source exit coordinate.
        corridor_x: Rightmost horizontal glide entry coordinate.
        lane_y: Target horizontal sweep lane Y coordinate.

    Returns:
        Smooth C1-continuous ``CubicSegment`` turning into ``(corridor_x, lane_y)``.
    """
    dy_turn = abs(lane_y - stub_pt.y)
    r_right = max(12.0, min(24.0, dy_turn * 0.45))
    return _base.CubicSegment(
        p0=stub_pt,
        p1=measure.Point(corridor_x + r_right, stub_pt.y),
        p2=measure.Point(corridor_x + r_right, lane_y),
        p3=measure.Point(corridor_x, lane_y),
    )


def _check_sweep_clean(
    seg_turn: _base.CubicSegment,
    glide_end: measure.Point,
    seg_rise: _base.CubicSegment,
    owner_ids: set[str],
    target_id: str,
    all_boxes: Sequence[layout.PlacedBox],
) -> bool:
    """Verify a 3-piece sweep clears every box interior in ``all_boxes``.

    Args:
        seg_turn: Right-side U-turn cubic.
        glide_end: Left endpoint of the horizontal glide.
        seg_rise: Left-gutter rise cubic.
        owner_ids: Box IDs of source owners.
        target_id: Destination box ID.
        all_boxes: All placed boxes in the diagram.

    Returns:
        ``True`` if no segment or curve enters any box interior.
    """
    other_rects = [
        pb.bounds
        for pb in all_boxes
        if pb.box.id not in owner_ids and pb.box.id != target_id
    ]
    own_tgt_rects = [
        pb.bounds
        for pb in all_boxes
        if pb.box.id in owner_ids or pb.box.id == target_id
    ]
    all_rects = [pb.bounds for pb in all_boxes]
    return not (
        _cubic_hits_any(seg_turn, other_rects)
        or _cubic_hits_any(seg_turn, own_tgt_rects, t_start=0.06, t_end=1.0)
        or _segment_hits_any(seg_turn.p3, glide_end, all_rects)
        or _cubic_hits_any(seg_rise, other_rects)
        or _cubic_hits_any(seg_rise, own_tgt_rects, t_start=0.0, t_end=0.94)
    )


def _sample_sweep_segments(
    curves: Sequence[_base.CubicSegment],
    glide: tuple[measure.Point, measure.Point],
    *,
    samples: int = 20,
) -> tuple[tuple[measure.Point, measure.Point], ...]:
    """Linearize a sweep's glide and cubics into segments for crossing tests.

    Args:
        curves: Cubic segments composing the sweep.
        glide: Horizontal glide endpoint pair.
        samples: Subdivisions per cubic segment.

    Returns:
        Tuple of 2D line segments approximating the sweep.
    """
    segs: list[tuple[measure.Point, measure.Point]] = [glide]
    for c in curves:
        prev = _geometry.eval_cubic(c, 0.0)
        for i in range(1, samples + 1):
            cur = _geometry.eval_cubic(c, i / samples)
            segs.append((prev, cur))
            prev = cur
    return tuple(segs)


def _count_sweep_crossings(
    cand_segs: Sequence[tuple[measure.Point, measure.Point]],
    committed: Sequence[_CommittedSweep],
    target_id: str,
) -> int:
    """Count crossings between ``cand_segs`` and different-target sweeps.

    Args:
        cand_segs: Sampled segments of the candidate sweep.
        committed: Previously committed sweeps.
        target_id: Destination heap box ID.

    Returns:
        Number of segment-pair intersections against other targets.
    """
    count = 0
    for sweep in committed:
        if sweep.target_id == target_id:
            continue
        for a1, a2 in cand_segs:
            for b1, b2 in sweep.segments:
                if _geometry.segment_to_segment_distance(a1, a2, b1, b2) < 1e-3:
                    count += 1
    return count


def _candidate_lane_ys(
    owner: layout.PlacedBox,
    target: layout.PlacedBox,
    stub_pt: measure.Point,
    *,
    is_self: bool,
    bottom_lane_y: float,
    top_lane_y: float,
) -> list[tuple[float, float]]:
    """Build directional candidate ``(lane_y, right_turn_x)`` lanes for a sweep.

    Prefers routing upward into an open inter-box gap (or top lane) when the
    target sits above the source, and prefers a tight local loop directly below
    the box for standalone self-loops.

    Args:
        owner: Source box.
        target: Destination box.
        stub_pt: Source exit coordinate.
        is_self: ``True`` if ``owner`` and ``target`` are identical.
        bottom_lane_y: Next available exterior bottom lane Y.
        top_lane_y: Next available exterior top lane Y.

    Returns:
        Ordered list of candidate ``(lane_y, right_turn_x)`` pairs.
    """
    local_right = max(owner.bounds.right, target.bounds.right) + 8.0
    if is_self:
        return [
            (owner.bounds.bottom + SELF_LOOP_DROP, owner.bounds.right + 8.0),
            (bottom_lane_y, local_right + 10.0),
        ]

    cands: list[tuple[float, float]] = []
    if target.body_bounds.cy < stub_pt.y:
        if target.bounds.bottom + 10.0 <= owner.bounds.top:
            gap_y = (target.bounds.bottom + owner.bounds.top) / 2.0
            cands.append((gap_y, local_right))
        cands.extend((
            (top_lane_y, local_right + 8.0),
            (bottom_lane_y, local_right + 12.0),
        ))
    else:
        if owner.bounds.bottom + 10.0 <= target.bounds.top:
            gap_y = (owner.bounds.bottom + target.bounds.top) / 2.0
            cands.append((gap_y, local_right))
        cands.extend((
            (bottom_lane_y, local_right + 8.0),
            (top_lane_y, local_right + 12.0),
        ))
    return cands


def _format_cubic_chain(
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
    """Cubic-Bezier spline router with activity-split bundled stems.

    Attributes:
        join_arrows: When ``True`` (default), merge same-activity arrows
            targeting the same heap object into G1-continuous bundled stems
            and merge same-target sweeps sharing an inter-box gap corridor.
    """

    def __init__(self, *, join_arrows: bool = True) -> None:
        """Initialize the curved router.

        Args:
            join_arrows: Enable activity-split bundled stems and shared sweeps.
        """
        self._join_arrows = join_arrows

    @property
    def join_arrows(self) -> bool:
        """Whether activity-split arrow joining is enabled."""
        return self._join_arrows

    @property
    def name(self) -> str:
        """Unique routing identifier."""
        return "curved"

    def route(self, diagram: layout.LaidOutDiagram) -> _base.RoutedDiagram:
        """Route all connectors using smooth cubic Bezier curves.

        Args:
            diagram: Positioned ``LaidOutDiagram``.

        Returns:
            ``RoutedDiagram`` with smooth curved connectors, shared trunks,
            and exact analytic Bezier bounds.
        """
        box_map = diagram.box_map()
        ordered_ports = _orthogonal._order_ports(diagram, box_map)
        if not ordered_ports:
            return _base.RoutedDiagram(laid_out=diagram, edges=(), trunks=())

        all_boxes = diagram.all_boxes()
        max_bottom = max(b.bounds.bottom for b in all_boxes)
        min_top = min(b.bounds.top for b in all_boxes)

        # Precompute dots, stubs, and which ports require sweeps.
        port_geom: dict[str, tuple[measure.Point, measure.Point, bool]] = {}
        sweep_by_group: dict[tuple[str, bool], list[measure.PortSpec]] = {}
        for port in ordered_ports:
            owner = box_map[port.owner_id]
            target = box_map[port.target_id]
            dot = measure.Point(
                owner.x + port.local_anchor.x,
                owner.y + port.local_anchor.y,
            )
            src_right = owner.x + port.local_source_box.right
            stub_pt = measure.Point(
                max(owner.bounds.right, src_right) + STUB_LEN,
                dot.y,
            )
            junc_x = (
                min(target.bounds.left, target.body_bounds.left)
                - JUNCTION_OFFSET
            )
            is_sweep = (port.owner_id == port.target_id) or (
                stub_pt.x >= junc_x - 10.0
            )
            port_geom[port.id] = (dot, stub_pt, is_sweep)
            if is_sweep:
                sweep_by_group.setdefault(
                    (port.target_id, port.is_active), []
                ).append(port)

        # Identify self-loops sharing a local gap corridor with another sweep
        # of the same (target_id, is_active).
        self_can_join: set[str] = set()
        if self._join_arrows:
            for (tid, _is_act), sws in sweep_by_group.items():
                selfs = [p for p in sws if p.owner_id == tid]
                non_selfs = [p for p in sws if p.owner_id != tid]
                if selfs and non_selfs:
                    tbox = box_map[tid]
                    if any(
                        tbox.bounds.bottom + 10.0
                        <= box_map[ns.owner_id].bounds.top
                        for ns in non_selfs
                    ):
                        self_can_join.update(sp.id for sp in selfs)

        # Group ports into activity-split terminal trunks vs. unjoined solos.
        target_slots: dict[
            str, list[tuple[str, float, list[measure.PortSpec], bool]]
        ] = {}
        if self._join_arrows:
            groups: dict[tuple[str, bool], list[measure.PortSpec]] = {}
            solo_selfs: list[measure.PortSpec] = []
            for port in ordered_ports:
                if port.owner_id == port.target_id and (
                    port.id not in self_can_join
                ):
                    solo_selfs.append(port)
                else:
                    groups.setdefault(
                        (port.target_id, port.is_active), []
                    ).append(port)

            for (tid, is_act), members in groups.items():
                tbox = box_map[tid]
                fwd_ys = [
                    port_geom[m.id][0].y
                    for m in members
                    if m.owner_id != tid
                    and box_map[m.owner_id].bounds.right < tbox.bounds.left
                ]
                ys = fwd_ys or [port_geom[m.id][0].y for m in members]
                desired_y = sorted(ys)[len(ys) // 2]

                # Narrow-corridor check for forward members.
                fwd_gaps = [
                    tbox.body_bounds.left - port_geom[m.id][1].x
                    for m in members
                    if not port_geom[m.id][2]
                ]
                corridor_ok = (not fwd_gaps) or min(fwd_gaps) >= MIN_CORRIDOR_PX
                if len(members) >= 2 and corridor_ok:
                    target_slots.setdefault(tid, []).append((
                        "trunk",
                        desired_y,
                        members,
                        is_act,
                    ))
                else:
                    for m in members:
                        target_slots.setdefault(tid, []).append((
                            "solo",
                            port_geom[m.id][0].y,
                            [m],
                            is_act,
                        ))
            for sp in solo_selfs:
                target_slots.setdefault(sp.target_id, []).append((
                    "self",
                    box_map[sp.target_id].body_bounds.bottom + 50.0,
                    [sp],
                    sp.is_active,
                ))
        else:
            for port in ordered_ports:
                is_self = port.owner_id == port.target_id
                desired_y = (
                    box_map[port.target_id].body_bounds.bottom + 50.0
                    if is_self
                    else port_geom[port.id][0].y
                )
                target_slots.setdefault(port.target_id, []).append((
                    "solo",
                    desired_y,
                    [port],
                    port.is_active,
                ))

        # Assign arrival Y slots and create terminal SharedTrunks.
        slot_y_for_port: dict[str, float] = {}
        trunk_info: dict[
            tuple[str, bool],
            tuple[str, measure.Point, measure.Point, _base.ArrowHead],
        ] = {}
        routed_trunks: list[_base.SharedTrunk] = []

        for tid, items in target_slots.items():
            items.sort(key=lambda item: (item[1], item[2][0].id))
            tbox = box_map[tid]
            body = tbox.body_bounds
            pad = min(6.0, body.height * 0.25)
            n = len(items)
            for idx, (kind, desired_y, members, is_act) in enumerate(items):
                if n == 1:
                    sy = max(body.top + pad, min(body.bottom - pad, desired_y))
                    if body.height < 14.0:
                        sy = body.cy
                else:
                    sy = (
                        body.top
                        + pad
                        + (body.height - 2.0 * pad) * (idx / (n - 1))
                    )
                for m in members:
                    slot_y_for_port[m.id] = sy
                if kind == "trunk":
                    tip = measure.Point(body.left, sy)
                    junc = measure.Point(
                        min(tbox.bounds.left, body.left) - JUNCTION_OFFSET,
                        sy,
                    )
                    head = _geometry.make_arrowhead(junc, tip)
                    act_tag = "active" if is_act else "inactive"
                    trunk_id = f"trunk:{tid}:left:{act_tag}"
                    trunk_info[tid, is_act] = (trunk_id, junc, tip, head)
                    retracted = measure.Point(tip.x - ARROW_RETRACT, tip.y)
                    stem_d = (
                        f"M {junc.x:.2f} {junc.y:.2f} "
                        f"L {retracted.x:.2f} {retracted.y:.2f}"
                    )
                    tbounds = _geometry.edge_bounds(
                        dot=junc,
                        arrowhead=head,
                        polyline=(junc, tip),
                        curves=(),
                    )
                    routed_trunks.append(
                        _base.SharedTrunk(
                            id=trunk_id,
                            target_id=tid,
                            edge_ids=tuple(m.id for m in members),
                            is_active=is_act,
                            join_point=junc,
                            path_d=stem_d,
                            arrowhead=head,
                            polyline=(junc, tip),
                            curves=(),
                            bounds=tbounds,
                        )
                    )

        edges_by_port: dict[str, _base.RoutedEdge] = {}
        committed_sweeps: list[_CommittedSweep] = []
        used_gap_ys: list[float] = []
        bottom_idx = 0
        top_idx = 0
        stride = _geometry.SHAFT_CLEARANCE + _geometry.STROKE_WIDTH + 6.0

        # 1. Commit merged shared-corridor sweeps first (e.g., selfRef + prev).
        if self._join_arrows:
            for (tid, is_act), sws in sweep_by_group.items():
                eligible = [
                    p for p in sws if p.owner_id != tid or p.id in self_can_join
                ]
                if len(eligible) < 2 or (tid, is_act) not in trunk_info:
                    continue
                tbox = box_map[tid]
                below_owners = [
                    box_map[p.owner_id]
                    for p in eligible
                    if p.owner_id != tid
                    and tbox.bounds.bottom + 10.0
                    <= box_map[p.owner_id].bounds.top
                ]
                if not below_owners:
                    continue
                lane_y = (
                    tbox.bounds.bottom
                    + min(ob.bounds.top for ob in below_owners)
                ) / 2.0
                trunk_id, junc, _tip, head = trunk_info[tid, is_act]
                corridor_x = max(
                    max(box_map[p.owner_id].bounds.right for p in eligible)
                    + 12.0,
                    tbox.bounds.right + 12.0,
                )
                gx, seg_rise = _compute_gutter_rise(
                    junc, tbox, all_boxes, lane_y
                )
                glide_end = measure.Point(gx, lane_y)

                turns: list[
                    tuple[
                        measure.PortSpec,
                        measure.Point,
                        measure.Point,
                        _base.CubicSegment,
                    ]
                ] = []
                all_ok = True
                for p in eligible:
                    dot, stub, _is_sw = port_geom[p.id]
                    seg_t = _route_uturn_to_corridor(stub, corridor_x, lane_y)
                    if not _check_sweep_clean(
                        seg_t, glide_end, seg_rise, {p.owner_id}, tid, all_boxes
                    ):
                        all_ok = False
                        break
                    turns.append((p, dot, stub, seg_t))
                if not all_ok:
                    continue

                act_tag = "active" if is_act else "inactive"
                corridor_pt = measure.Point(corridor_x, lane_y)
                shared_d = (
                    f"M {corridor_x:.2f} {lane_y:.2f} "
                    f"L {glide_end.x:.2f} {glide_end.y:.2f} "
                    f"C {seg_rise.p1.x:.2f} {seg_rise.p1.y:.2f}, "
                    f"{seg_rise.p2.x:.2f} {seg_rise.p2.y:.2f}, "
                    f"{seg_rise.p3.x:.2f} {seg_rise.p3.y:.2f}"
                )
                sbounds = _geometry.edge_bounds(
                    dot=corridor_pt,
                    arrowhead=None,
                    polyline=(corridor_pt, glide_end),
                    curves=(seg_rise,),
                )
                routed_trunks.append(
                    _base.SharedTrunk(
                        id=f"sweep-trunk:{tid}:{act_tag}",
                        target_id=tid,
                        edge_ids=tuple(p.id for p in eligible),
                        is_active=is_act,
                        join_point=corridor_pt,
                        path_d=shared_d,
                        arrowhead=None,
                        polyline=(corridor_pt, glide_end),
                        curves=(seg_rise,),
                        bounds=sbounds,
                    )
                )
                used_gap_ys.append(lane_y)

                merged_segs = _sample_sweep_segments(
                    (*(seg_t for _, _, _, seg_t in turns), seg_rise),
                    (corridor_pt, glide_end),
                )
                committed_sweeps.append(
                    _CommittedSweep(
                        target_id=tid,
                        segments=merged_segs,
                        max_x=max(max(a.x, b.x) for a, b in merged_segs),
                        min_y=min(min(a.y, b.y) for a, b in merged_segs),
                        max_y=max(max(a.y, b.y) for a, b in merged_segs),
                    )
                )

                for p, dot, stub, seg_t in turns:
                    path_d = _format_cubic_chain(dot, stub, (seg_t,))
                    ebounds = _geometry.edge_bounds(
                        dot=dot,
                        arrowhead=head,
                        polyline=(dot, stub),
                        curves=(seg_t,),
                    )
                    edges_by_port[p.id] = _base.RoutedEdge(
                        port_id=p.id,
                        owner_id=p.owner_id,
                        target_id=p.target_id,
                        is_active=p.is_active,
                        path_d=path_d,
                        dot=dot,
                        arrowhead=head,
                        polyline=(dot, stub, corridor_pt),
                        curves=(seg_t,),
                        bounds=ebounds,
                        trunk_id=trunk_id,
                    )

        # 2. Route all remaining forward and sweep connectors.
        for port in ordered_ports:
            if port.id in edges_by_port:
                continue
            owner = box_map[port.owner_id]
            target = box_map[port.target_id]
            is_self = port.owner_id == port.target_id
            dot, stub_pt, _is_sw = port_geom[port.id]

            tinfo = (
                trunk_info.get((port.target_id, port.is_active))
                if (not is_self or port.id in self_can_join)
                else None
            )
            if tinfo is not None:
                trunk_id: str | None = tinfo[0]
                end_pt = tinfo[1]
                tip_pt = tinfo[2]
                head = tinfo[3]
            else:
                trunk_id = None
                sy = slot_y_for_port[port.id]
                tip_pt = measure.Point(target.body_bounds.left, sy)
                end_pt = measure.Point(tip_pt.x - ARROW_RETRACT, sy)
                head = _geometry.make_arrowhead(
                    measure.Point(tip_pt.x - 10.0, sy), tip_pt
                )

            inter_obs = [
                pb.bounds.expand(4.0)
                for pb in all_boxes
                if pb.box.id not in {port.owner_id, port.target_id}
            ]

            if not is_self and stub_pt.x < end_pt.x - 10.0:
                curves = _route_forward_horizontal(stub_pt, end_pt, inter_obs)
                path_d = _format_cubic_chain(dot, stub_pt, curves)
                ebounds = _geometry.edge_bounds(
                    dot=dot,
                    arrowhead=head,
                    polyline=(dot, stub_pt),
                    curves=curves,
                )
                edges_by_port[port.id] = _base.RoutedEdge(
                    port_id=port.id,
                    owner_id=port.owner_id,
                    target_id=port.target_id,
                    is_active=port.is_active,
                    path_d=path_d,
                    dot=dot,
                    arrowhead=head,
                    polyline=(dot, stub_pt, end_pt),
                    curves=curves,
                    bounds=ebounds,
                    trunk_id=trunk_id,
                )
                continue

            # Directional, crossing-avoiding 3-piece sweep.
            b_lane = (
                max_bottom + _geometry.EXTERIOR_MARGIN + bottom_idx * stride
            )
            t_lane = min_top - _geometry.EXTERIOR_MARGIN - top_idx * stride
            raw_cands = _candidate_lane_ys(
                owner,
                target,
                stub_pt,
                is_self=is_self,
                bottom_lane_y=b_lane,
                top_lane_y=t_lane,
            )
            expanded_cands: list[tuple[float, float]] = []
            for cy, crx in raw_cands:
                is_ext = abs(cy - b_lane) < 1e-3 or abs(cy - t_lane) < 1e-3
                y_lo = min(stub_pt.y, cy)
                y_hi = max(stub_pt.y, cy)
                outer_x = crx
                for sweep in committed_sweeps:
                    if sweep.target_id != port.target_id and not (
                        y_hi < sweep.min_y or y_lo > sweep.max_y
                    ):
                        outer_x = max(outer_x, sweep.max_x + 8.0)
                if is_ext:
                    expanded_cands.append((cy, outer_x))
                else:
                    for off_idx, dy in enumerate((0.0, -5.5, 5.5)):
                        cand_y = cy + dy
                        if all(abs(cand_y - uy) >= 5.0 for uy in used_gap_ys):
                            expanded_cands.append((
                                cand_y,
                                outer_x + off_idx * 7.0,
                            ))

            best_score: tuple[int, int, float] | None = None
            chosen: (
                tuple[
                    _base.CubicSegment,
                    measure.Point,
                    _base.CubicSegment,
                    float,
                    tuple[tuple[measure.Point, measure.Point], ...],
                ]
                | None
            ) = None
            for cand_y, cand_rx in expanded_cands:
                gx, seg_rise = _compute_gutter_rise(
                    end_pt, target, all_boxes, cand_y
                )
                eff_rx = max(cand_rx, stub_pt.x + 6.0, gx + 12.0)
                seg_t = _route_uturn_to_corridor(stub_pt, eff_rx, cand_y)
                glide_end = measure.Point(gx, cand_y)
                is_clean = _check_sweep_clean(
                    seg_t,
                    glide_end,
                    seg_rise,
                    {port.owner_id},
                    port.target_id,
                    all_boxes,
                )
                segs = _sample_sweep_segments(
                    (seg_t, seg_rise), (seg_t.p3, glide_end)
                )
                crossings = _count_sweep_crossings(
                    segs, committed_sweeps, port.target_id
                )
                approx_len = (
                    abs(cand_y - stub_pt.y)
                    + abs(eff_rx - gx)
                    + abs(end_pt.y - cand_y)
                    + 2.0 * abs(eff_rx - stub_pt.x)
                )
                score = (0 if is_clean else 1, crossings, approx_len)
                if best_score is None or score < best_score:
                    best_score = score
                    chosen = (seg_t, glide_end, seg_rise, cand_y, segs)

            if chosen is None:
                # Fallback to exterior bottom lane if all gap slots were filled.
                gx, seg_rise = _compute_gutter_rise(
                    end_pt, target, all_boxes, b_lane
                )
                eff_rx = max(
                    owner.bounds.right + 16.0, stub_pt.x + 6.0, gx + 12.0
                )
                seg_t = _route_uturn_to_corridor(stub_pt, eff_rx, b_lane)
                glide_end = measure.Point(gx, b_lane)
                segs = _sample_sweep_segments(
                    (seg_t, seg_rise), (seg_t.p3, glide_end)
                )
                chosen = (seg_t, glide_end, seg_rise, b_lane, segs)

            seg_t, glide_end, seg_rise, used_y, used_segs = chosen
            if abs(used_y - b_lane) < 1e-3:
                bottom_idx += 1
            elif abs(used_y - t_lane) < 1e-3:
                top_idx += 1
            else:
                used_gap_ys.append(used_y)

            committed_sweeps.append(
                _CommittedSweep(
                    target_id=port.target_id,
                    segments=used_segs,
                    max_x=max(max(a.x, b.x) for a, b in used_segs),
                    min_y=min(min(a.y, b.y) for a, b in used_segs),
                    max_y=max(max(a.y, b.y) for a, b in used_segs),
                )
            )
            path_d = (
                f"M {dot.x:.2f} {dot.y:.2f} "
                f"L {stub_pt.x:.2f} {stub_pt.y:.2f} "
                f"C {seg_t.p1.x:.2f} {seg_t.p1.y:.2f}, "
                f"{seg_t.p2.x:.2f} {seg_t.p2.y:.2f}, "
                f"{seg_t.p3.x:.2f} {seg_t.p3.y:.2f} "
                f"L {glide_end.x:.2f} {glide_end.y:.2f} "
                f"C {seg_rise.p1.x:.2f} {seg_rise.p1.y:.2f}, "
                f"{seg_rise.p2.x:.2f} {seg_rise.p2.y:.2f}, "
                f"{seg_rise.p3.x:.2f} {seg_rise.p3.y:.2f}"
            )
            curves = (seg_t, seg_rise)
            ebounds = _geometry.edge_bounds(
                dot=dot,
                arrowhead=head,
                polyline=(dot, stub_pt, seg_t.p3, glide_end),
                curves=curves,
            )
            edges_by_port[port.id] = _base.RoutedEdge(
                port_id=port.id,
                owner_id=port.owner_id,
                target_id=port.target_id,
                is_active=port.is_active,
                path_d=path_d,
                dot=dot,
                arrowhead=head,
                polyline=(dot, stub_pt, seg_t.p3, glide_end, end_pt),
                curves=curves,
                bounds=ebounds,
                trunk_id=trunk_id,
            )

        ordered_edges = tuple(edges_by_port[p.id] for p in ordered_ports)
        return _base.RoutedDiagram(
            laid_out=diagram,
            edges=ordered_edges,
            trunks=tuple(routed_trunks),
        )


CURVED_ROUTER = CurvedRouter()
_base.register_router(CURVED_ROUTER, replace=True)
