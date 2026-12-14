"""Orthogonal visibility-graph A* connector router with snapped merge buses."""

import bisect
import heapq
import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pycodevis import layout, measure
from pycodevis.routing import _base, _geometry

BEND_PENALTY = 18.0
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


@dataclass
class _RouteStats:
    """Optional zero-overhead diagnostics collected during ``route()``."""

    bvg_base_builds: int = 0
    bvg_spliced_calls: int = 0
    distinct_unexpanded_keys: int = 0
    astar_calls: int = 0
    astar_pops_unique: int = 0
    astar_stale_pops_skipped: int = 0
    astar_neighbor_evals: int = 0
    astar_edge_pen_queries: int = 0
    astar_unique_dir_edges: int = 0
    astar_cap_hits: int = 0
    exterior_fallback_count: int = 0
    fast_hits: int = 0
    fast_misses: int = 0

    def as_dict(self) -> dict[str, int]:
        """Return counters as a plain dictionary."""
        return {
            "bvg_base_builds": self.bvg_base_builds,
            "bvg_spliced_calls": self.bvg_spliced_calls,
            "distinct_unexpanded_keys": self.distinct_unexpanded_keys,
            "astar_calls": self.astar_calls,
            "astar_pops_unique": self.astar_pops_unique,
            "astar_stale_pops_skipped": self.astar_stale_pops_skipped,
            "astar_neighbor_evals": self.astar_neighbor_evals,
            "astar_edge_pen_queries": self.astar_edge_pen_queries,
            "astar_unique_dir_edges": self.astar_unique_dir_edges,
            "astar_cap_hits": self.astar_cap_hits,
            "exterior_fallback_count": self.exterior_fallback_count,
            "fast_hits": self.fast_hits,
            "fast_misses": self.fast_misses,
        }


@dataclass(frozen=True, slots=True)
class _AxisSeg:
    """Normalized axis-aligned committed segment indexed in ``_SegmentIndex``."""

    lo: float
    hi: float
    fixed: float
    target_id: str
    rec_alias_ok: bool
    rec: _RoutedSegmentRecord


class _SegmentIndex:
    """Per-``route()`` spatial index over committed shaft segments.

    Partitions exact horizontal (``p1.y == p2.y``) and exact vertical
    (``p1.x == p2.x``) segments into ``6.0 px`` coordinate buckets while
    routing any non-axis-aligned segments through ``diag_segs``. Every distance
    query uses a conservative ``1e-6`` guard band around routing thresholds,
    falling back to ``_geometry.segment_to_segment_distance`` near boundaries
    for 100% ULP parity.
    """

    def __init__(self) -> None:
        self.records: list[_RoutedSegmentRecord] = []
        self._bin_size: float = _geometry.SHAFT_CLEARANCE
        self._h_buckets: dict[int, list[_AxisSeg]] = {}
        self._v_buckets: dict[int, list[_AxisSeg]] = {}
        self._h_keys: list[int] = []
        self._v_keys: list[int] = []
        self._diag_segs: list[_RoutedSegmentRecord] = []

    def __bool__(self) -> bool:
        return bool(self.records)

    def add(self, rec: _RoutedSegmentRecord) -> None:
        """Append ``rec`` and index it into its exact orientation bucket."""
        self.records.append(rec)
        p1, p2 = rec.p1, rec.p2
        bin_size = self._bin_size
        alias_ok = (
            math.hypot(p2.x - rec.target_tip.x, p2.y - rec.target_tip.y)
            <= _geometry.ALIAS_CORRIDOR_PX
        )
        if p1.y == p2.y:
            lo, hi = (p1.x, p2.x) if p1.x <= p2.x else (p2.x, p1.x)
            b = math.floor(p1.y / bin_size)
            bucket = self._h_buckets.get(b)
            if bucket is None:
                self._h_buckets[b] = [
                    _AxisSeg(lo, hi, p1.y, rec.target_id, alias_ok, rec)
                ]
                bisect.insort(self._h_keys, b)
            else:
                bucket.append(
                    _AxisSeg(lo, hi, p1.y, rec.target_id, alias_ok, rec)
                )
        elif p1.x == p2.x:
            lo, hi = (p1.y, p2.y) if p1.y <= p2.y else (p2.y, p1.y)
            b = math.floor(p1.x / bin_size)
            bucket = self._v_buckets.get(b)
            if bucket is None:
                self._v_buckets[b] = [
                    _AxisSeg(lo, hi, p1.x, rec.target_id, alias_ok, rec)
                ]
                bisect.insort(self._v_keys, b)
            else:
                bucket.append(
                    _AxisSeg(lo, hi, p1.x, rec.target_id, alias_ok, rec)
                )
        else:
            self._diag_segs.append(rec)

    def has_shaft_conflict_hv(
        self,
        *,
        is_h: bool,
        fixed: float,
        lo: float,
        hi: float,
        p1: measure.Point,
        p2: measure.Point,
        target_id: str,
        target_tip: measure.Point,
    ) -> bool:
        """Return whether exact H/V segment ``p1->p2`` conflicts with shafts."""
        if not self.records:
            return False
        if hi - lo < 1e-6:
            return False
        clearance = _geometry.SHAFT_CLEARANCE
        clearance_sq = clearance * clearance
        thresh = clearance - 1e-3
        bin_size = self._bin_size
        p2_alias_ok = (
            math.hypot(p2.x - target_tip.x, p2.y - target_tip.y)
            <= _geometry.ALIAS_CORRIDOR_PX
        )
        buckets = self._h_buckets if is_h else self._v_buckets
        keys = self._h_keys if is_h else self._v_keys
        b_lo = math.floor((fixed - clearance) / bin_size)
        b_hi = math.floor((fixed + clearance) / bin_size) + 1
        k_lo = bisect.bisect_left(keys, b_lo)
        k_hi = bisect.bisect_left(keys, b_hi)
        for k_idx in range(k_lo, k_hi):
            for seg in buckets[keys[k_idx]]:
                d_perp = abs(fixed - seg.fixed)
                if d_perp > clearance:
                    continue
                d_para = (
                    lo - seg.hi
                    if lo > seg.hi
                    else (seg.lo - hi if seg.lo > hi else 0.0)
                )
                if d_para > clearance:
                    continue
                if d_para * d_para + d_perp * d_perp > clearance_sq:
                    continue
                if seg.hi - seg.lo < 1e-6:
                    continue
                dist = math.hypot(d_para, d_perp)
                if abs(dist - thresh) < 1e-6:
                    dist = _geometry.segment_to_segment_distance(
                        p1, p2, seg.rec.p1, seg.rec.p2
                    )
                if dist >= thresh:
                    continue
                if (
                    seg.target_id == target_id
                    and p2_alias_ok
                    and seg.rec_alias_ok
                ):
                    continue
                return True
        if self._diag_segs:
            return _segment_conflicts_with_shafts(
                p1,
                p2,
                target_id=target_id,
                target_tip=target_tip,
                existing=self._diag_segs,
            )
        return False

    def has_shaft_conflict(
        self,
        p1: measure.Point,
        p2: measure.Point,
        *,
        target_id: str,
        target_tip: measure.Point,
    ) -> bool:
        """Check parallel shaft clearance for any segment ``p1->p2``.

        Returns:
            ``True`` when ``p1->p2`` violates parallel shaft clearance.
        """
        if not self.records:
            return False
        if p1.y == p2.y:
            lo, hi = (p1.x, p2.x) if p1.x <= p2.x else (p2.x, p1.x)
            return self.has_shaft_conflict_hv(
                is_h=True,
                fixed=p1.y,
                lo=lo,
                hi=hi,
                p1=p1,
                p2=p2,
                target_id=target_id,
                target_tip=target_tip,
            )
        if p1.x == p2.x:
            lo, hi = (p1.y, p2.y) if p1.y <= p2.y else (p2.y, p1.y)
            return self.has_shaft_conflict_hv(
                is_h=False,
                fixed=p1.x,
                lo=lo,
                hi=hi,
                p1=p1,
                p2=p2,
                target_id=target_id,
                target_tip=target_tip,
            )
        return _segment_conflicts_with_shafts(
            p1,
            p2,
            target_id=target_id,
            target_tip=target_tip,
            existing=self.records,
        )

    def count_crossings_hv(
        self,
        *,
        is_h: bool,
        fixed: float,
        lo: float,
        hi: float,
        p1: measure.Point,
        p2: measure.Point,
        target_id: str,
    ) -> int:
        """Count different-target intersections for exact H/V ``p1->p2``.

        Returns:
            Number of intersecting different-target committed segments.
        """
        if not self.records:
            return 0
        count = 0
        same_buckets = self._h_buckets if is_h else self._v_buckets
        same_keys = self._h_keys if is_h else self._v_keys
        cross_buckets = self._v_buckets if is_h else self._h_buckets
        cross_keys = self._v_keys if is_h else self._h_keys
        bin_size = self._bin_size

        sb_lo = math.floor((fixed - 1e-3) / bin_size)
        sb_hi = math.floor((fixed + 1e-3) / bin_size) + 1
        sk_lo = bisect.bisect_left(same_keys, sb_lo)
        sk_hi = bisect.bisect_left(same_keys, sb_hi)
        for k_idx in range(sk_lo, sk_hi):
            for seg in same_buckets[same_keys[k_idx]]:
                if seg.target_id == target_id:
                    continue
                d_perp = abs(fixed - seg.fixed)
                if d_perp > 2e-3:
                    continue
                d_para = (
                    lo - seg.hi
                    if lo > seg.hi
                    else (seg.lo - hi if seg.lo > hi else 0.0)
                )
                if d_para > 2e-3:
                    continue
                dist = math.hypot(d_para, d_perp)
                if abs(dist - 1e-3) < 1e-6:
                    dist = _geometry.segment_to_segment_distance(
                        p1, p2, seg.rec.p1, seg.rec.p2
                    )
                if dist < 1e-3:
                    count += 1

        cb_lo = math.floor((lo - 1e-3) / bin_size)
        cb_hi = math.floor((hi + 1e-3) / bin_size) + 1
        ck_lo = bisect.bisect_left(cross_keys, cb_lo)
        ck_hi = bisect.bisect_left(cross_keys, cb_hi)
        for k_idx in range(ck_lo, ck_hi):
            for seg in cross_buckets[cross_keys[k_idx]]:
                if seg.target_id == target_id:
                    continue
                d_along = (
                    lo - seg.fixed
                    if seg.fixed < lo
                    else (seg.fixed - hi if seg.fixed > hi else 0.0)
                )
                if d_along > 2e-3:
                    continue
                d_cross = (
                    seg.lo - fixed
                    if fixed < seg.lo
                    else (fixed - seg.hi if fixed > seg.hi else 0.0)
                )
                if d_cross > 2e-3:
                    continue
                dist = math.hypot(d_along, d_cross)
                if abs(dist - 1e-3) < 1e-6:
                    dist = _geometry.segment_to_segment_distance(
                        p1, p2, seg.rec.p1, seg.rec.p2
                    )
                if dist < 1e-3:
                    count += 1

        if self._diag_segs:
            count += _seg_crosses_diff_target(
                p1, p2, self._diag_segs, target_id
            )
        return count

    def count_diff_target_crossings(
        self,
        p1: measure.Point,
        p2: measure.Point,
        target_id: str,
    ) -> int:
        """Count different-target intersections for any segment ``p1->p2``.

        Returns:
            Number of intersecting different-target committed segments.
        """
        if not self.records:
            return 0
        if p1.y == p2.y:
            lo, hi = (p1.x, p2.x) if p1.x <= p2.x else (p2.x, p1.x)
            return self.count_crossings_hv(
                is_h=True,
                fixed=p1.y,
                lo=lo,
                hi=hi,
                p1=p1,
                p2=p2,
                target_id=target_id,
            )
        if p1.x == p2.x:
            lo, hi = (p1.y, p2.y) if p1.y <= p2.y else (p2.y, p1.y)
            return self.count_crossings_hv(
                is_h=False,
                fixed=p1.x,
                lo=lo,
                hi=hi,
                p1=p1,
                p2=p2,
                target_id=target_id,
            )
        return _seg_crosses_diff_target(p1, p2, self.records, target_id)


@dataclass(frozen=True, slots=True)
class _BaseGrid:
    """Cached 2D difference-array visibility base grid for one obstacle set."""

    xs: tuple[float, ...]
    ys: tuple[float, ...]
    x_to_idx: dict[float, int]
    y_to_idx: dict[float, int]
    obstacles: tuple[measure.Rect, ...]
    obs_bounds_eps: tuple[tuple[float, float, float, float], ...]
    blocked_node: bytearray
    blocked_h: bytearray
    blocked_v: bytearray


@dataclass(frozen=True, slots=True)
class _SplicedGrid:
    """Flat-indexed visibility grid with exact unquantized start/goal spliced."""

    xs: tuple[float, ...]
    ys: tuple[float, ...]
    gx: int
    gy: int
    blocked_node: bytearray
    blocked_h: bytearray
    blocked_v: bytearray
    start_idx: int
    goal_idx: int


def _rasterize_base_grid(
    obstacles: tuple[measure.Rect, ...],
    diag_bounds: measure.Rect,
) -> _BaseGrid:
    """Build a 2D difference-array base visibility grid in O(B log G + Gx*Gy).

    Returns:
        Pre-rasterized ``_BaseGrid`` for ``obstacles``.
    """
    margin = _geometry.EXTERIOR_MARGIN
    eps = 1e-6
    xs_set: set[float] = {
        _geometry.quantize_coord(diag_bounds.left - margin),
        _geometry.quantize_coord(diag_bounds.right + margin),
    }
    ys_set: set[float] = {
        _geometry.quantize_coord(diag_bounds.top - margin),
        _geometry.quantize_coord(diag_bounds.bottom + margin),
    }
    obs_bounds_eps: list[tuple[float, float, float, float]] = []
    for obs in obstacles:
        ox0 = obs.x
        ox1 = obs.x + obs.width
        oy0 = obs.y
        oy1 = obs.y + obs.height
        xs_set.add(_geometry.quantize_coord(ox0))
        xs_set.add(_geometry.quantize_coord(ox1))
        ys_set.add(_geometry.quantize_coord(oy0))
        ys_set.add(_geometry.quantize_coord(oy1))
        le = ox0 + eps
        re = ox1 - eps
        te = oy0 + eps
        be = oy1 - eps
        if le < re and te < be:
            obs_bounds_eps.append((le, re, te, be))

    xs = tuple(sorted(xs_set))
    ys = tuple(sorted(ys_set))
    gx = len(xs)
    gy = len(ys)

    def _stamp_2d(
        rows: int,
        cols: int,
        rects: list[tuple[int, int, int, int]],
    ) -> bytearray:
        if rows <= 0 or cols <= 0:
            return bytearray()
        stride = cols + 1
        diff = [0] * ((rows + 1) * stride)
        for r0, r1, c0, c1 in rects:
            if r0 >= r1 or c0 >= c1:
                continue
            off0 = r0 * stride
            off1 = r1 * stride
            diff[off0 + c0] += 1
            diff[off0 + c1] -= 1
            diff[off1 + c0] -= 1
            diff[off1 + c1] += 1
        out = bytearray(rows * cols)
        prev_row = [0] * cols
        for r in range(rows):
            acc = 0
            row_off = r * stride
            out_off = r * cols
            for c in range(cols):
                acc += diff[row_off + c]
                val = prev_row[c] + acc
                prev_row[c] = val
                if val > 0:
                    out[out_off + c] = 1
        return out

    node_rects: list[tuple[int, int, int, int]] = []
    h_rects: list[tuple[int, int, int, int]] = []
    v_rects: list[tuple[int, int, int, int]] = []

    for le, re, te, be in obs_bounds_eps:
        # Strict point_in_rect: le < x < re and te < y < be
        nx0 = bisect.bisect_right(xs, le)
        nx1 = bisect.bisect_left(xs, re)
        ny0 = bisect.bisect_right(ys, te)
        ny1 = bisect.bisect_left(ys, be)
        if nx0 < nx1 and ny0 < ny1:
            node_rects.append((ny0, ny1, nx0, nx1))

        # Closed H-edge overlap: te <= y <= be and xs[xi+1] >= le and xs[xi] <= re
        ey0 = bisect.bisect_left(ys, te)
        ey1 = bisect.bisect_right(ys, be)
        hx0 = max(0, bisect.bisect_left(xs, le) - 1)
        hx1 = min(gx - 1, bisect.bisect_right(xs, re))
        if ey0 < ey1 and hx0 < hx1:
            h_rects.append((ey0, ey1, hx0, hx1))

        # Closed V-edge overlap: le <= x <= re and ys[yi+1] >= te and ys[yi] <= be
        ex0 = bisect.bisect_left(xs, le)
        ex1 = bisect.bisect_right(xs, re)
        vy0 = max(0, bisect.bisect_left(ys, te) - 1)
        vy1 = min(gy - 1, bisect.bisect_right(ys, be))
        if ex0 < ex1 and vy0 < vy1:
            v_rects.append((vy0, vy1, ex0, ex1))

    blocked_node = _stamp_2d(gy, gx, node_rects)
    blocked_h = _stamp_2d(gy, gx - 1, h_rects)
    blocked_v = _stamp_2d(gy - 1, gx, v_rects)

    return _BaseGrid(
        xs=xs,
        ys=ys,
        x_to_idx={x: i for i, x in enumerate(xs)},
        y_to_idx={y: i for i, y in enumerate(ys)},
        obstacles=obstacles,
        obs_bounds_eps=tuple(obs_bounds_eps),
        blocked_node=blocked_node,
        blocked_h=blocked_h,
        blocked_v=blocked_v,
    )


def _splice_endpoints(
    base: _BaseGrid,
    start: measure.Point,
    goal: measure.Point,
) -> _SplicedGrid:
    """Splice exact unquantized ``start`` and ``goal`` into ``base``.

    Returns:
        Flat-indexed ``_SplicedGrid`` containing ``start`` and ``goal``.

    Raises:
        ValueError: If ``start`` or ``goal`` has non-finite coordinates.
    """
    base_xs = base.xs
    base_ys = base.ys
    base_gx = len(base_xs)

    xs_list = list(base_xs)
    if start.x not in base.x_to_idx:
        bisect.insort(xs_list, start.x)
    if goal.x not in base.x_to_idx and goal.x != start.x:
        bisect.insort(xs_list, goal.x)
    ys_list = list(base_ys)
    if start.y not in base.y_to_idx:
        bisect.insort(ys_list, start.y)
    if goal.y not in base.y_to_idx and goal.y != start.y:
        bisect.insort(ys_list, goal.y)

    xs = tuple(xs_list)
    ys = tuple(ys_list)
    gx = len(xs)
    gy = len(ys)

    old_xi = [base.x_to_idx.get(x, -1) for x in xs]
    old_yi = [base.y_to_idx.get(y, -1) for y in ys]

    obs_eps = base.obs_bounds_eps
    obstacles = base.obstacles

    # 1) Node walkability: O(1) copy for base cells, exact check on spliced lines
    blocked_node = bytearray(gy * gx)
    base_bn = base.blocked_node
    for yi in range(gy):
        oyi = old_yi[yi]
        row_off = yi * gx
        if oyi >= 0:
            base_row_off = oyi * base_gx
            for xi in range(gx):
                oxi = old_xi[xi]
                if oxi >= 0:
                    blocked_node[row_off + xi] = base_bn[base_row_off + oxi]
                else:
                    x = xs[xi]
                    y = ys[yi]
                    for le, re, te, be in obs_eps:
                        if le < x < re and te < y < be:
                            blocked_node[row_off + xi] = 1
                            break
        else:
            y = ys[yi]
            row_obs = [(le, re) for le, re, te, be in obs_eps if te < y < be]
            if row_obs:
                for xi in range(gx):
                    x = xs[xi]
                    for le, re in row_obs:
                        if le < x < re:
                            blocked_node[row_off + xi] = 1
                            break

    # Exact endpoint survival matching build_visibility_graph (:429-435)
    start_idx = -1
    goal_idx = -1
    sx, sy = start.x, start.y
    gx_pt, gy_pt = goal.x, goal.y
    for yi, y in enumerate(ys):
        near_sy = abs(y - sy) < 1e-9
        near_gy = abs(y - gy_pt) < 1e-9
        if not (near_sy or near_gy):
            continue
        row_off = yi * gx
        for xi, x in enumerate(xs):
            if (near_sy and abs(x - sx) < 1e-9) or (
                near_gy and abs(x - gx_pt) < 1e-9
            ):
                blocked_node[row_off + xi] = 0
            if x == sx and y == sy:
                start_idx = row_off + xi
            if x == gx_pt and y == gy_pt:
                goal_idx = row_off + xi

    if start_idx < 0 or goal_idx < 0:
        raise ValueError(
            "Start or goal coordinate could not be indexed in visibility grid."
        )

    # 2) H-edge walkability
    h_cols = gx - 1
    base_h_cols = base_gx - 1
    blocked_h = bytearray(gy * h_cols)
    base_bh = base.blocked_h
    for yi in range(gy):
        oyi = old_yi[yi]
        y = ys[yi]
        h_row_off = yi * h_cols
        if oyi >= 0:
            base_h_off = oyi * base_h_cols
            row_obs_full: list[measure.Rect] | None = None
            for xi in range(h_cols):
                oxi0 = old_xi[xi]
                oxi1 = old_xi[xi + 1]
                if oxi0 >= 0 and oxi1 == oxi0 + 1:
                    blocked_h[h_row_off + xi] = base_bh[base_h_off + oxi0]
                else:
                    if row_obs_full is None:
                        row_obs_full = [
                            obs
                            for obs in obstacles
                            if obs.y + 1e-6 <= y <= obs.y + obs.height - 1e-6
                        ]
                    if row_obs_full:
                        pu = measure.Point(xs[xi], y)
                        pv = measure.Point(xs[xi + 1], y)
                        if _segment_hits_any(pu, pv, row_obs_full):
                            blocked_h[h_row_off + xi] = 1
        else:
            row_obs_full = [
                obs
                for obs in obstacles
                if obs.y + 1e-6 <= y <= obs.y + obs.height - 1e-6
            ]
            if row_obs_full:
                for xi in range(h_cols):
                    pu = measure.Point(xs[xi], y)
                    pv = measure.Point(xs[xi + 1], y)
                    if _segment_hits_any(pu, pv, row_obs_full):
                        blocked_h[h_row_off + xi] = 1

    # 3) V-edge walkability
    v_rows = gy - 1
    blocked_v = bytearray(v_rows * gx)
    base_bv = base.blocked_v
    for xi in range(gx):
        oxi = old_xi[xi]
        x = xs[xi]
        if oxi >= 0:
            col_obs_full: list[measure.Rect] | None = None
            for yi in range(v_rows):
                oyi0 = old_yi[yi]
                oyi1 = old_yi[yi + 1]
                if oyi0 >= 0 and oyi1 == oyi0 + 1:
                    blocked_v[yi * gx + xi] = base_bv[oyi0 * base_gx + oxi]
                else:
                    if col_obs_full is None:
                        col_obs_full = [
                            obs
                            for obs in obstacles
                            if obs.x + 1e-6 <= x <= obs.x + obs.width - 1e-6
                        ]
                    if col_obs_full:
                        pu = measure.Point(x, ys[yi])
                        pv = measure.Point(x, ys[yi + 1])
                        if _segment_hits_any(pu, pv, col_obs_full):
                            blocked_v[yi * gx + xi] = 1
        else:
            col_obs_full = [
                obs
                for obs in obstacles
                if obs.x + 1e-6 <= x <= obs.x + obs.width - 1e-6
            ]
            if col_obs_full:
                for yi in range(v_rows):
                    pu = measure.Point(x, ys[yi])
                    pv = measure.Point(x, ys[yi + 1])
                    if _segment_hits_any(pu, pv, col_obs_full):
                        blocked_v[yi * gx + xi] = 1

    return _SplicedGrid(
        xs=xs,
        ys=ys,
        gx=gx,
        gy=gy,
        blocked_node=blocked_node,
        blocked_h=blocked_h,
        blocked_v=blocked_v,
        start_idx=start_idx,
        goal_idx=goal_idx,
    )


class _LocalGridCache:
    """Strictly per-``route()`` obstacle and base visibility-grid cache."""

    def __init__(
        self,
        all_boxes: Sequence[layout.PlacedBox],
        diag_bounds: measure.Rect,
        stats: _RouteStats | None = None,
    ) -> None:
        self._raw = tuple(pb.bounds for pb in all_boxes)
        self._exp = tuple(
            pb.bounds.expand(_geometry.OBSTACLE_PAD) for pb in all_boxes
        )
        self._diag_bounds = diag_bounds
        self._stats = stats
        self._base_cache: dict[tuple[int, ...], _BaseGrid] = {}
        self._raw_base: _BaseGrid | None = None

    def raw_base_grid(self) -> _BaseGrid:
        """Return lazily cached unpadded-obstacle base grid for fallbacks."""
        if self._raw_base is None:
            self._raw_base = _rasterize_base_grid(self._raw, self._diag_bounds)
        return self._raw_base

    def obstacles_for(
        self,
        start: measure.Point,
        goal: measure.Point,
    ) -> tuple[tuple[int, ...], tuple[measure.Rect, ...]]:
        """Return ``(unexpanded_key, obstacles)`` matching ``_expanded_obstacles_for``."""
        unexp_idxs: list[int] = []
        sx, sy = start.x, start.y
        gx, gy = goal.x, goal.y
        eps = 1e-6
        for i, exp in enumerate(self._exp):
            le = exp.x + eps
            re = exp.x + exp.width - eps
            te = exp.y + eps
            be = exp.y + exp.height - eps
            if (le < sx < re and te < sy < be) or (
                le < gx < re and te < gy < be
            ):
                unexp_idxs.append(i)
        key = tuple(unexp_idxs)
        if not key:
            return key, self._exp
        key_set = set(key)
        obs = tuple(
            self._raw[i] if i in key_set else self._exp[i]
            for i in range(len(self._exp))
        )
        return key, obs

    def spliced_grid(
        self,
        key: tuple[int, ...],
        obstacles: tuple[measure.Rect, ...],
        start: measure.Point,
        goal: measure.Point,
    ) -> _SplicedGrid:
        """Return a spliced flat visibility grid for ``(start, goal)``."""
        base = self._base_cache.get(key)
        if base is None:
            base = _rasterize_base_grid(obstacles, self._diag_bounds)
            self._base_cache[key] = base
            if self._stats is not None:
                self._stats.bvg_base_builds += 1
                self._stats.distinct_unexpanded_keys = len(self._base_cache)
        if self._stats is not None:
            self._stats.bvg_spliced_calls += 1
        return _splice_endpoints(base, start, goal)


def _solve_orthogonal_astar_fast(
    grid: _SplicedGrid,
    *,
    bend_penalty: float = BEND_PENALTY,
    shaft_penalty: float = DIFF_TARGET_SHAFT_PENALTY,
    crossing_penalty: float = CROSSING_PENALTY,
    max_expansions: int = MAX_ASTAR_EXPANSIONS,
    target_id: str = "",
    target_tip: measure.Point | None = None,
    seg_index: _SegmentIndex | None = None,
    stats: _RouteStats | None = None,
) -> tuple[measure.Point, ...] | None:
    """Flat-integer A* matching ``solve_orthogonal_astar`` bit-for-bit.

    Iterates valid neighbor directions in exact order ``(1, 0, 3, 2)``
    (``-x, +x, -y, +y``) so ``itertools.count()`` heap tie-breaking matches
    ``build_visibility_graph``. Uses a closed set (valid under non-negative
    penalties and grid Euclidean lengths ``>= ΔManhattan``; counts only unique
    non-stale pops toward ``max_expansions``, incremented before goal check)
    and a fresh per-call directed-edge penalty cache.

    Returns:
        Simplified shortest-cost polyline, or ``None`` if unreachable/capped.

    Raises:
        ValueError: If any penalty is negative.
    """
    if bend_penalty < 0.0 or shaft_penalty < 0.0 or crossing_penalty < 0.0:
        raise ValueError(
            "Fast orthogonal A* requires non-negative bend, shaft, and "
            "crossing penalties."
        )
    if stats is not None:
        stats.astar_calls += 1

    xs = grid.xs
    ys = grid.ys
    gx = grid.gx
    gy = grid.gy
    h_cols = gx - 1
    blocked_node = grid.blocked_node
    blocked_h = grid.blocked_h
    blocked_v = grid.blocked_v
    start_idx = grid.start_idx
    goal_idx = grid.goal_idx

    goal_x = xs[goal_idx % gx]
    goal_y = ys[goal_idx // gx]
    tip = (
        target_tip if target_tip is not None else measure.Point(goal_x, goal_y)
    )

    num_nodes = gx * gy
    num_states = num_nodes * 5
    closed = bytearray(num_states)
    g_score = [math.inf] * num_states
    parent = [-1] * num_states

    has_existing = seg_index is not None and bool(seg_index)
    shaft_cache: list[float | None] | None = (
        [None] * (num_nodes * 4) if has_existing else None
    )
    cross_h_cache: list[float | None] | None = (
        [None] * (gy * h_cols)
        if has_existing and crossing_penalty > 0.0
        else None
    )
    cross_v_cache: list[float | None] | None = (
        [None] * ((gy - 1) * gx)
        if has_existing and crossing_penalty > 0.0
        else None
    )

    start_state = start_idx * 5  # prev_dir == -1 -> offset 0
    g_score[start_state] = 0.0
    counter = itertools.count()
    sx = xs[start_idx % gx]
    sy = ys[start_idx // gx]
    open_heap: list[tuple[float, int, int]] = [
        (abs(sx - goal_x) + abs(sy - goal_y), next(counter), start_state)
    ]

    heappop = heapq.heappop
    heappush = heapq.heappush

    expansions = 0
    while open_heap and expansions < max_expansions:
        _f, _tie, state = heappop(open_heap)
        if closed[state]:
            if stats is not None:
                stats.astar_stale_pops_skipped += 1
            continue
        closed[state] = 1
        expansions += 1
        if stats is not None:
            stats.astar_pops_unique += 1

        u = state // 5
        prev_dir = (state % 5) - 1
        if u == goal_idx:
            rev: list[measure.Point] = []
            cur = state
            while cur != -1:
                cn = cur // 5
                rev.append(measure.Point(xs[cn % gx], ys[cn // gx]))
                cur = parent[cur]
            rev.reverse()
            return _geometry.simplify_polyline(rev)

        cur_g = g_score[state]
        yi, xi = divmod(u, gx)
        ux = xs[xi]
        uy = ys[yi]
        h_row_off = yi * h_cols
        u_dir_base = u * 4

        # Exact neighbor iteration order (1=-x, 0=+x, 3=-y, 2=+y) matching
        # build_visibility_graph (:451-466).
        for edge_dir in (1, 0, 3, 2):
            if edge_dir == 1:
                if xi == 0:
                    continue
                v = u - 1
                if blocked_node[v] or blocked_h[h_row_off + xi - 1]:
                    continue
                vx = xs[xi - 1]
                vy = uy
                length = abs(vx - ux)
                is_h = True
                undir_idx = h_row_off + xi - 1
            elif edge_dir == 0:
                if xi + 1 >= gx:
                    continue
                v = u + 1
                if blocked_node[v] or blocked_h[h_row_off + xi]:
                    continue
                vx = xs[xi + 1]
                vy = uy
                length = abs(vx - ux)
                is_h = True
                undir_idx = h_row_off + xi
            elif edge_dir == 3:
                if yi == 0:
                    continue
                v = u - gx
                if blocked_node[v] or blocked_v[(yi - 1) * gx + xi]:
                    continue
                vx = ux
                vy = ys[yi - 1]
                length = abs(vy - uy)
                is_h = False
                undir_idx = (yi - 1) * gx + xi
            else:
                if yi + 1 >= gy:
                    continue
                v = u + gx
                if blocked_node[v] or blocked_v[yi * gx + xi]:
                    continue
                vx = ux
                vy = ys[yi + 1]
                length = abs(vy - uy)
                is_h = False
                undir_idx = yi * gx + xi

            if stats is not None:
                stats.astar_neighbor_evals += 1
            turn_cost = (
                bend_penalty if prev_dir != -1 and prev_dir != edge_dir else 0.0
            )
            shaft_cost = 0.0
            cross_cost = 0.0
            if has_existing and seg_index is not None:
                assert shaft_cache is not None
                dkey = u_dir_base + edge_dir
                sc = shaft_cache[dkey]
                if sc is None:
                    pu = measure.Point(ux, uy)
                    pv = measure.Point(vx, vy)
                    if is_h:
                        lo, hi = (ux, vx) if ux <= vx else (vx, ux)
                        hit = seg_index.has_shaft_conflict_hv(
                            is_h=True,
                            fixed=uy,
                            lo=lo,
                            hi=hi,
                            p1=pu,
                            p2=pv,
                            target_id=target_id,
                            target_tip=tip,
                        )
                    else:
                        lo, hi = (uy, vy) if uy <= vy else (vy, uy)
                        hit = seg_index.has_shaft_conflict_hv(
                            is_h=False,
                            fixed=ux,
                            lo=lo,
                            hi=hi,
                            p1=pu,
                            p2=pv,
                            target_id=target_id,
                            target_tip=tip,
                        )
                    sc = shaft_penalty if hit else 0.0
                    shaft_cache[dkey] = sc
                    if stats is not None:
                        stats.astar_edge_pen_queries += 1
                        stats.astar_unique_dir_edges += 1
                shaft_cost = sc

                if crossing_penalty > 0.0:
                    ccache = cross_h_cache if is_h else cross_v_cache
                    assert ccache is not None
                    cc = ccache[undir_idx]
                    if cc is None:
                        pu = measure.Point(ux, uy)
                        pv = measure.Point(vx, vy)
                        if is_h:
                            lo, hi = (ux, vx) if ux <= vx else (vx, ux)
                            cnt = seg_index.count_crossings_hv(
                                is_h=True,
                                fixed=uy,
                                lo=lo,
                                hi=hi,
                                p1=pu,
                                p2=pv,
                                target_id=target_id,
                            )
                        else:
                            lo, hi = (uy, vy) if uy <= vy else (vy, uy)
                            cnt = seg_index.count_crossings_hv(
                                is_h=False,
                                fixed=ux,
                                lo=lo,
                                hi=hi,
                                p1=pu,
                                p2=pv,
                                target_id=target_id,
                            )
                        cc = crossing_penalty * cnt
                        ccache[undir_idx] = cc
                    cross_cost = cc

            cand_g = cur_g + length + turn_cost + shaft_cost + cross_cost
            nxt = v * 5 + (edge_dir + 1)
            if cand_g < g_score[nxt]:
                g_score[nxt] = cand_g
                parent[nxt] = state
                heappush(
                    open_heap,
                    (
                        cand_g + (abs(vx - goal_x) + abs(vy - goal_y)),
                        next(counter),
                        nxt,
                    ),
                )

    if stats is not None and open_heap:
        stats.astar_cap_hits += 1
    return None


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


def _try_fast_candidates_both(
    stub_pt: measure.Point,
    approach_pt: measure.Point,
    obstacles: Sequence[measure.Rect],
    *,
    target_id: str,
    target_tip: measure.Point,
    existing: Sequence[_RoutedSegmentRecord],
    seg_index: _SegmentIndex | None = None,
) -> tuple[tuple[measure.Point, ...] | None, tuple[measure.Point, ...] | None]:
    """Evaluate fast candidates once for both crossing modes.

    Returns:
        Pair ``(best_zero_cross, best_any)`` of candidate polylines.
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
        clear = True
        for i in range(len(simp) - 1):
            a, b = simp[i], simp[i + 1]
            if _segment_hits_any(a, b, obstacles):
                clear = False
                break
            if seg_index is not None:
                if seg_index.has_shaft_conflict(
                    a, b, target_id=target_id, target_tip=target_tip
                ):
                    clear = False
                    break
            elif _segment_conflicts_with_shafts(
                a,
                b,
                target_id=target_id,
                target_tip=target_tip,
                existing=existing,
            ):
                clear = False
                break
        if not clear:
            continue
        if seg_index is not None:
            crossings = sum(
                seg_index.count_diff_target_crossings(
                    simp[i], simp[i + 1], target_id
                )
                for i in range(len(simp) - 1)
            )
        else:
            crossings = _count_diff_target_crossings(simp, existing, target_id)
        score = (crossings, max(0, len(simp) - 2), _polyline_length(simp))
        if best is None or score < best[0]:
            best = (score, simp)

    if best is None:
        return None, None
    best_any = best[1]
    best_zero = best_any if best[0][0] == 0 else None
    return best_zero, best_any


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
    best_zero, best_any = _try_fast_candidates_both(
        stub_pt,
        approach_pt,
        obstacles,
        target_id=target_id,
        target_tip=target_tip,
        existing=existing,
    )
    return best_any if allow_crossings else best_zero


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

    pen_cache: dict[tuple[int, int], tuple[float, float]] = {}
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
                cached = pen_cache.get((u, v))
                if cached is None:
                    sc = (
                        shaft_penalty
                        if _segment_conflicts_with_shafts(
                            nodes[u],
                            nodes[v],
                            target_id=target_id,
                            target_tip=tip,
                            existing=existing,
                        )
                        else 0.0
                    )
                    cc = (
                        crossing_penalty
                        * _seg_crosses_diff_target(
                            nodes[u], nodes[v], existing, target_id
                        )
                        if crossing_penalty > 0.0
                        else 0.0
                    )
                    cached = (sc, cc)
                    pen_cache[u, v] = cached
                shaft_cost, cross_cost = cached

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


def _exterior_perimeter_paths(
    esc_side: str,
    esc_pt: measure.Point,
    ent_side: str,
    ent_pt: measure.Point,
    left_x: float,
    top_y: float,
    right_x: float,
    bottom_y: float,
) -> list[tuple[measure.Point, ...]]:
    """Return 1 or 2 orthogonal corner sequences connecting two perimeter points."""
    if esc_side == ent_side:
        return [(esc_pt, ent_pt)]
    corners = {
        "TL": measure.Point(left_x, top_y),
        "TR": measure.Point(right_x, top_y),
        "BR": measure.Point(right_x, bottom_y),
        "BL": measure.Point(left_x, bottom_y),
    }
    adj: dict[tuple[str, str], tuple[str, ...]] = {
        ("R", "B"): ("BR",),
        ("B", "R"): ("BR",),
        ("R", "T"): ("TR",),
        ("T", "R"): ("TR",),
        ("L", "B"): ("BL",),
        ("B", "L"): ("BL",),
        ("L", "T"): ("TL",),
        ("T", "L"): ("TL",),
    }
    pair = (esc_side, ent_side)
    if pair in adj:
        return [(esc_pt, *(corners[k] for k in adj[pair]), ent_pt)]
    # Opposite sides: try both clockwise and counter-clockwise around perimeter.
    if pair == ("R", "L"):
        return [
            (esc_pt, corners["BR"], corners["BL"], ent_pt),
            (esc_pt, corners["TR"], corners["TL"], ent_pt),
        ]
    if pair == ("L", "R"):
        return [
            (esc_pt, corners["BL"], corners["BR"], ent_pt),
            (esc_pt, corners["TL"], corners["TR"], ent_pt),
        ]
    if pair == ("T", "B"):
        return [
            (esc_pt, corners["TR"], corners["BR"], ent_pt),
            (esc_pt, corners["TL"], corners["BL"], ent_pt),
        ]
    return [
        (esc_pt, corners["BR"], corners["TR"], ent_pt),
        (esc_pt, corners["BL"], corners["TL"], ent_pt),
    ]


def _reverses_into_tip(
    pts: Sequence[measure.Point],
    tip_pt: measure.Point | None,
) -> bool:
    """Return whether ``pts`` ends with a 180-degree reversal into ``tip_pt``."""
    if tip_pt is None or len(pts) < 2:
        return False
    prev_pt, end_pt = pts[-2], pts[-1]
    dx1 = end_pt.x - prev_pt.x
    dy1 = end_pt.y - prev_pt.y
    dx2 = tip_pt.x - end_pt.x
    dy2 = tip_pt.y - end_pt.y
    return dx1 * dx2 + dy1 * dy2 < -1e-6


def _exterior_lane_fallback(
    stub_pt: measure.Point,
    approach_pt: measure.Point,
    diagram_bounds: measure.Rect,
    lane_index: int,
    *,
    obstacles: Sequence[measure.Rect] = (),
    tip_pt: measure.Point | None = None,
    raw_base: _BaseGrid | None = None,
) -> tuple[measure.Point, ...]:
    """Route around the exterior perimeter on a dedicated obstacle-safe lane.

    Args:
        stub_pt: Source exit coordinate.
        approach_pt: Target approach coordinate.
        diagram_bounds: Global bounding box of all diagram boxes.
        lane_index: Dedicated fallback lane index (0, 1, 2, ...).
        obstacles: Optional unpadded obstacle rectangles to avoid on exit and
            entry legs.
        tip_pt: Optional arrowhead tip used to prevent 180-degree reversals at
            ``approach_pt``.
        raw_base: Optional pre-rasterized unpadded base grid for boxed-in
            obstacle-only A* fallback.

    Returns:
        Simplified obstacle-safe orthogonal polyline from ``stub_pt`` to
        ``approach_pt``.
    """
    stride = _geometry.SHAFT_CLEARANCE + _geometry.STROKE_WIDTH
    offset = _geometry.EXTERIOR_MARGIN + lane_index * stride
    left_x = diagram_bounds.left - offset
    right_x = diagram_bounds.right + offset
    top_y = diagram_bounds.top - offset
    bottom_y = diagram_bounds.bottom + offset
    default_path = _geometry.simplify_polyline((
        stub_pt,
        measure.Point(right_x, stub_pt.y),
        measure.Point(right_x, bottom_y),
        measure.Point(approach_pt.x, bottom_y),
        approach_pt,
    ))
    if not obstacles:
        return default_path

    def _is_clear(pts: Sequence[measure.Point]) -> bool:
        return not any(
            _segment_hits_any(pts[i], pts[i + 1], obstacles)
            for i in range(len(pts) - 1)
        )

    if _is_clear(default_path) and not _reverses_into_tip(default_path, tip_pt):
        return default_path

    escapes: list[tuple[str, measure.Point]] = [
        (side, pt)
        for side, pt in (
            ("R", measure.Point(right_x, stub_pt.y)),
            ("B", measure.Point(stub_pt.x, bottom_y)),
            ("T", measure.Point(stub_pt.x, top_y)),
            ("L", measure.Point(left_x, stub_pt.y)),
        )
        if not _segment_hits_any(stub_pt, pt, obstacles)
    ]
    entries: list[tuple[str, measure.Point]] = [
        (side, pt)
        for side, pt in (
            ("B", measure.Point(approach_pt.x, bottom_y)),
            ("T", measure.Point(approach_pt.x, top_y)),
            ("R", measure.Point(right_x, approach_pt.y)),
            ("L", measure.Point(left_x, approach_pt.y)),
        )
        if not _segment_hits_any(pt, approach_pt, obstacles)
    ]

    best_path: tuple[measure.Point, ...] | None = None
    best_len = math.inf
    for esc_side, esc_pt in escapes:
        for ent_side, ent_pt in entries:
            for perim in _exterior_perimeter_paths(
                esc_side,
                esc_pt,
                ent_side,
                ent_pt,
                left_x,
                top_y,
                right_x,
                bottom_y,
            ):
                cand = _geometry.simplify_polyline((
                    stub_pt,
                    *perim,
                    approach_pt,
                ))
                if _reverses_into_tip(cand, tip_pt):
                    continue
                if not _is_clear(cand):
                    continue
                cand_len = _polyline_length(cand)
                if cand_len < best_len:
                    best_len = cand_len
                    best_path = cand
    if best_path is not None:
        return best_path

    # Boxed-in fallback: run unpadded obstacle-only A* (zero shaft/crossing
    # penalties so Manhattan heuristic guides search cleanly around obstacles).
    base = (
        raw_base
        if raw_base is not None
        else _rasterize_base_grid(tuple(obstacles), diagram_bounds)
    )
    spliced = _splice_endpoints(base, stub_pt, approach_pt)
    astar_path = _solve_orthogonal_astar_fast(
        spliced,
        shaft_penalty=0.0,
        crossing_penalty=0.0,
        seg_index=None,
    )
    if astar_path is not None and not _reverses_into_tip(astar_path, tip_pt):
        return astar_path
    return default_path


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


def _stub_step_clear(
    start_x: float,
    cand_x: float,
    y: float,
    obstacles: Sequence[measure.Rect],
) -> bool:
    """Return whether horizontal stub ``start_x -> cand_x`` stays clear of boxes."""
    if not obstacles:
        return True
    lo = min(start_x, cand_x)
    hi = max(start_x, cand_x)
    for obs in obstacles:
        if (
            obs.top - 0.5 <= y <= obs.bottom + 0.5
            and hi >= obs.left - 1.0
            and lo <= obs.right + 1.0
        ):
            return False
    return True


def _clear_stub_x(
    stub: measure.Point,
    target_id: str,
    existing: Sequence[_RoutedSegmentRecord],
    obstacles: Sequence[measure.Rect] = (),
) -> measure.Point:
    """Stagger ``stub.x`` outward if another target occupies that vertical line.

    Stops advancing if the next stagger step would enter or pass within
    ``1.0 px`` of any obstacle rectangle in ``obstacles``.

    Args:
        stub: Initial source exit coordinate.
        target_id: Destination heap box ID.
        existing: Previously committed shaft segments.
        obstacles: Optional third-party box rectangles the stub must not enter.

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
        next_x = cur_x + BUS_SPLIT_STEP
        if not _stub_step_clear(stub.x, next_x, stub.y, obstacles):
            break
        cur_x = next_x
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

    def route(
        self,
        diagram: layout.LaidOutDiagram,
        *,
        _stats: _RouteStats | None = None,
    ) -> _base.RoutedDiagram:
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

        seg_index = _SegmentIndex()
        grid_cache = _LocalGridCache(all_boxes, diag_bounds, stats=_stats)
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
                non_owner_obs = [
                    pb.bounds for pb in all_boxes if pb.box.id != m.owner_id
                ]
                stub = _clear_stub_x(
                    meta.stub,
                    plan.target_id,
                    seg_index.records,
                    obstacles=non_owner_obs,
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
                unexp_key, exp_obs = grid_cache.obstacles_for(stub, jpt)
                mid, _ = _try_fast_candidates_both(
                    stub,
                    jpt,
                    exp_obs,
                    target_id=plan.target_id,
                    target_tip=tip_pt,
                    existing=seg_index.records,
                    seg_index=seg_index,
                )
                if mid is not None:
                    if _stats is not None:
                        _stats.fast_hits += 1
                else:
                    if _stats is not None:
                        _stats.fast_misses += 1
                    spliced = grid_cache.spliced_grid(
                        unexp_key, exp_obs, stub, jpt
                    )
                    mid = _solve_orthogonal_astar_fast(
                        spliced,
                        target_id=plan.target_id,
                        target_tip=tip_pt,
                        seg_index=seg_index,
                        stats=_stats,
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
            seg_index.add(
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
                    seg_index.add(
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
            non_owner_obs = [
                pb.bounds for pb in all_boxes if pb.box.id != port.owner_id
            ]
            stub_pt = _clear_stub_x(
                meta.stub,
                port.target_id,
                seg_index.records,
                obstacles=non_owner_obs,
            )
            approach_pt, tip_pt = port_arrival[port.id]
            unexp_key, exp_obs = grid_cache.obstacles_for(stub_pt, approach_pt)

            mid_path, fallback_fast_any = _try_fast_candidates_both(
                stub_pt,
                approach_pt,
                exp_obs,
                target_id=port.target_id,
                target_tip=tip_pt,
                existing=seg_index.records,
                seg_index=seg_index,
            )
            if mid_path is not None:
                if _stats is not None:
                    _stats.fast_hits += 1
            else:
                if _stats is not None:
                    _stats.fast_misses += 1
                spliced = grid_cache.spliced_grid(
                    unexp_key, exp_obs, stub_pt, approach_pt
                )
                mid_path = _solve_orthogonal_astar_fast(
                    spliced,
                    target_id=port.target_id,
                    target_tip=tip_pt,
                    seg_index=seg_index,
                    stats=_stats,
                )
            if mid_path is None:
                mid_path = fallback_fast_any
            if mid_path is None:
                mid_path = _exterior_lane_fallback(
                    stub_pt,
                    approach_pt,
                    diag_bounds,
                    fallback_lane,
                    obstacles=raw_obstacles,
                    tip_pt=tip_pt,
                    raw_base=grid_cache.raw_base_grid(),
                )
                fallback_lane += 1
                if _stats is not None:
                    _stats.exterior_fallback_count += 1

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
                seg_index.add(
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
