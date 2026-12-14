"""Shared synthetic stress topologies (T1-T8) and invariant oracle (H1-H9, S1-S6).

Used by both tracked CI tests (``tests/test_orthogonal_invariants.py``) and the
gitignored adversarial profiler (``benchmarks/profile_orthogonal.py``) so
synthetic geometries and invariant checks never drift between CI and benchmarks.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree as ET

from pycodevis import fonts, layout, measure, model, routing, svg, themes
from pycodevis.layout import _base as layout_base
from pycodevis.routing import _geometry

SVG_NS = "http://www.w3.org/2000/svg"
_PATH_TOKEN_RE = re.compile(r"[MLQ]|[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


# ---------------------------------------------------------------------------
# Trace & LaidOutDiagram construction helpers
# ---------------------------------------------------------------------------


def _measure_single_raw(raw: dict[str, Any]) -> measure.MeasuredDiagram:
    trace = model.parse_modern_trace(raw)
    step = model.prepare_step(
        trace.steps[0],
        model.ModelOptions(include_unreachable_heap_objects=True),
    )
    return measure.measure_steps(
        (step,),
        measure.MeasureOptions(),
        themes.default_typography(),
        fonts.default_font_engine(),
    )[0]


def _layout_raw(
    raw: dict[str, Any],
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    measured = _measure_single_raw(raw)
    return layout.get_layout(layout_name).layout(measured)


def build_t1_staggered_irrational_grid(
    n: int,
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    """T1: N boxes at unique non-aligned coordinates maximizing |xs|*|ys|.

    Places N heap boxes with irrational-like non-repeating x/y offsets so
    ``quantize_coord`` deduplicates nothing, plus N long cross-diagonal edges
    blocked from 0/1-bend fast paths by intervening boxes.
    """
    _ = layout_name  # Custom coordinates define T1's unaligned grid.
    n = max(4, n)
    heap: dict[str, Any] = {}
    for i in range(n):
        target = (i + n // 2) % n + 1
        val_pad = "x" * (1 + (i % 7) * 2)
        heap[str(i + 1)] = {
            "id": i + 1,
            "kind": "object",
            "type": f"Box{i % 5}",
            "fields": [
                {"name": f"f{val_pad}", "type": "int", "value": i},
                {"name": "link", "type": "Box", "value": {"ref": target}},
            ],
        }
    raw: dict[str, Any] = {
        "mainClass": "T1",
        "code": "class T1 {}",
        "steps": [
            {
                "line": 1,
                "method": "main",
                "class": "T1",
                "callStack": [
                    {
                        "method": "main",
                        "class": "T1",
                        "line": 1,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "root",
                                "type": "Box",
                                "value": {"ref": 1},
                            }
                        ],
                    }
                ],
                "heap": heap,
            }
        ],
    }
    measured = _measure_single_raw(raw)
    stack_placed, heap_origin_x = layout_base.place_stack_column(
        measured.stack_boxes
    )
    cols = max(2, math.isqrt(n))
    heap_placed: list[layout.PlacedBox] = []
    # Arrange in a staggered matrix with unique fractional x and y offsets so
    # boxes never overlap while every box edge yields a distinct grid line.
    col_stride = 260.0
    row_stride = 105.0
    for idx, box in enumerate(measured.heap_boxes):
        col = idx % cols
        row = idx // cols
        x = heap_origin_x + col * col_stride + ((idx * 17) % 13) * 3.13
        y = 20.0 + row * row_stride + ((idx * 11) % 9) * 2.17
        heap_placed.append(layout.PlacedBox(box=box, x=x, y=y))
    return layout.LaidOutDiagram(
        measured=measured,
        stack_boxes=stack_placed,
        heap_boxes=tuple(heap_placed),
    )


def build_t2_bipartite_crossing_curtain(
    n: int,
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    """T2: Reversed-permutation bipartite curtain forcing 100% fast-path miss."""
    _ = layout_name
    half = max(3, n // 2)
    heap: dict[str, Any] = {}
    locals_list: list[dict[str, Any]] = []
    for i in range(half):
        src_id = i + 1
        dst_id = half + (half - 1 - i) + 1
        heap[str(src_id)] = {
            "id": src_id,
            "kind": "object",
            "type": "Src",
            "fields": [
                {"name": "to", "type": "Dst", "value": {"ref": dst_id}},
            ],
        }
        heap[str(half + i + 1)] = {
            "id": half + i + 1,
            "kind": "object",
            "type": "Dst",
            "fields": [{"name": "v", "type": "int", "value": i}],
        }
        locals_list.append({
            "name": f"s{i}",
            "type": "Src",
            "value": {"ref": src_id},
        })
    raw: dict[str, Any] = {
        "mainClass": "T2",
        "code": "class T2 {}",
        "steps": [
            {
                "line": 1,
                "method": "main",
                "class": "T2",
                "callStack": [
                    {
                        "method": "main",
                        "class": "T2",
                        "line": 1,
                        "callId": 1,
                        "locals": locals_list[: min(4, half)],
                    }
                ],
                "heap": heap,
            }
        ],
    }
    measured = _measure_single_raw(raw)
    stack_placed, heap_origin_x = layout_base.place_stack_column(
        measured.stack_boxes
    )
    left_x = heap_origin_x
    right_x = heap_origin_x + 300.0
    heap_placed: list[layout.PlacedBox] = []
    by_id = {b.id: b for b in measured.heap_boxes}
    for i in range(half):
        sb = by_id[f"heap:{i + 1}"]
        db = by_id[f"heap:{half + i + 1}"]
        y = 20.0 + i * (max(sb.height, db.height) + 22.0)
        heap_placed.extend((
            layout.PlacedBox(box=sb, x=left_x, y=y),
            layout.PlacedBox(box=db, x=right_x, y=y),
        ))
    return layout.LaidOutDiagram(
        measured=measured,
        stack_boxes=stack_placed,
        heap_boxes=tuple(heap_placed),
    )


def build_t3_massive_same_side_fanin(
    n: int,
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    """T3: Mixed active/inactive fan-in + baffle wall targeting 2 central hubs."""
    _ = layout_name
    n = max(6, n)
    hub1_id = 1
    hub2_id = 2
    baffle_id = 3
    heap: dict[str, Any] = {
        str(hub1_id): {
            "id": hub1_id,
            "kind": "object",
            "type": "Hub",
            "fields": [{"name": "id", "type": "int", "value": 1}],
        },
        str(hub2_id): {
            "id": hub2_id,
            "kind": "object",
            "type": "Hub",
            "fields": [{"name": "id", "type": "int", "value": 2}],
        },
        str(baffle_id): {
            "id": baffle_id,
            "kind": "object",
            "type": "Baffle",
            "fields": [
                {"name": f"p{k}", "type": "int", "value": k} for k in range(4)
            ],
        },
    }
    inactive_locals: list[dict[str, Any]] = []
    active_locals: list[dict[str, Any]] = []
    src_count = max(4, n - 3)
    for i in range(src_count):
        oid = 4 + i
        tgt = hub1_id if i % 2 == 0 else hub2_id
        heap[str(oid)] = {
            "id": oid,
            "kind": "object",
            "type": "Holder",
            "fields": [{"name": "h", "type": "Hub", "value": {"ref": tgt}}],
        }
        if i < 4:
            inactive_locals.append({
                "name": f"in{i}",
                "type": "Hub",
                "value": {"ref": tgt},
            })
        elif i < 8:
            active_locals.append({
                "name": f"ac{i}",
                "type": "Hub",
                "value": {"ref": tgt},
            })
    raw: dict[str, Any] = {
        "mainClass": "T3",
        "code": "class T3 {}",
        "steps": [
            {
                "line": 1,
                "method": "sub",
                "class": "T3",
                "callStack": [
                    {
                        "method": "main",
                        "class": "T3",
                        "line": 1,
                        "callId": 1,
                        "locals": inactive_locals,
                    },
                    {
                        "method": "sub",
                        "class": "T3",
                        "line": 2,
                        "callId": 2,
                        "locals": active_locals,
                    },
                ],
                "heap": heap,
            }
        ],
    }
    measured = _measure_single_raw(raw)
    stack_placed, heap_origin_x = layout_base.place_stack_column(
        measured.stack_boxes
    )
    by_id = {b.id: b for b in measured.heap_boxes}
    heap_placed: list[layout.PlacedBox] = []
    # Place baffle between left sources and central hubs, and half of sources
    # to the right of hubs to trigger both left and bottom trunks.
    baffle_box = by_id[f"heap:{baffle_id}"]
    hub1_box = by_id[f"heap:{hub1_id}"]
    hub2_box = by_id[f"heap:{hub2_id}"]
    left_src_x = heap_origin_x
    baffle_x = left_src_x + 220.0
    hub_x = baffle_x + baffle_box.width + 64.0
    right_src_x = hub_x + max(hub1_box.width, hub2_box.width) + 70.0

    heap_placed.extend((
        layout.PlacedBox(box=baffle_box, x=baffle_x, y=90.0),
        layout.PlacedBox(box=hub1_box, x=hub_x, y=80.0),
        layout.PlacedBox(box=hub2_box, x=hub_x, y=230.0),
    ))

    left_y = 20.0
    right_y = 20.0
    for i in range(src_count):
        box = by_id[f"heap:{4 + i}"]
        if i % 3 != 2:
            heap_placed.append(
                layout.PlacedBox(box=box, x=left_src_x, y=left_y)
            )
            left_y += box.height + 20.0
        else:
            heap_placed.append(
                layout.PlacedBox(box=box, x=right_src_x, y=right_y)
            )
            right_y += box.height + 20.0

    return layout.LaidOutDiagram(
        measured=measured,
        stack_boxes=stack_placed,
        heap_boxes=tuple(heap_placed),
    )


def build_t4_single_container_fanout(
    n: int,
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    """T4: Single tall stack frame fanning out to N inverted-Y heap targets."""
    n = max(4, n)
    heap: dict[str, Any] = {}
    locals_list: list[dict[str, Any]] = []
    for i in range(n):
        oid = i + 1
        heap[str(oid)] = {
            "id": oid,
            "kind": "object",
            "type": "Leaf",
            "fields": [{"name": "v", "type": "int", "value": i}],
        }
    for i in range(n):
        locals_list.append({
            "name": f"ref{i}",
            "type": "Leaf",
            "value": {"ref": n - i},
        })
    raw: dict[str, Any] = {
        "mainClass": "T4",
        "code": "class T4 {}",
        "steps": [
            {
                "line": 1,
                "method": "main",
                "class": "T4",
                "callStack": [
                    {
                        "method": "main",
                        "class": "T4",
                        "line": 1,
                        "callId": 1,
                        "locals": locals_list,
                    }
                ],
                "heap": heap,
            }
        ],
    }
    return _layout_raw(raw, layout_name=layout_name)


def build_t5_cyclic_doubly_linked_and_selfrefs(
    n: int,
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    """T5: Cyclic doubly-linked list + self-references stressing bottom arrivals."""
    n = max(4, n)
    heap: dict[str, Any] = {}
    for i in range(n):
        oid = i + 1
        nxt = (i + 1) % n + 1
        prv = (i - 1) % n + 1
        heap[str(oid)] = {
            "id": oid,
            "kind": "object",
            "type": "DNode",
            "fields": [
                {"name": "next", "type": "DNode", "value": {"ref": nxt}},
                {"name": "prev", "type": "DNode", "value": {"ref": prv}},
                {"name": "selfRef", "type": "DNode", "value": {"ref": oid}},
            ],
        }
    raw: dict[str, Any] = {
        "mainClass": "T5",
        "code": "class T5 {}",
        "steps": [
            {
                "line": 1,
                "method": "main",
                "class": "T5",
                "callStack": [
                    {
                        "method": "main",
                        "class": "T5",
                        "line": 1,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "head",
                                "type": "DNode",
                                "value": {"ref": 1},
                            },
                            {
                                "name": "tail",
                                "type": "DNode",
                                "value": {"ref": n},
                            },
                        ],
                    }
                ],
                "heap": heap,
            }
        ],
    }
    return _layout_raw(raw, layout_name=layout_name)


def build_t6_dense_2d_matrix(
    n: int,
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    """T6: k x k 2D matrix of heap boxes with right, down, and diagonal links."""
    _ = layout_name
    k = max(2, round(math.sqrt(max(4, n))))
    total = k * k
    heap: dict[str, Any] = {}
    for r in range(k):
        for c in range(k):
            oid = r * k + c + 1
            fields: list[dict[str, Any]] = [
                {"name": "id", "type": "int", "value": oid},
            ]
            if c + 1 < k:
                fields.append({
                    "name": "right",
                    "type": "Cell",
                    "value": {"ref": r * k + (c + 1) + 1},
                })
            if r + 1 < k:
                fields.append({
                    "name": "down",
                    "type": "Cell",
                    "value": {"ref": (r + 1) * k + c + 1},
                })
            if (r + c) % 2 == 0 and r + 1 < k and c + 2 < k:
                fields.append({
                    "name": "jump",
                    "type": "Cell",
                    "value": {"ref": (r + 1) * k + (c + 2) + 1},
                })
            heap[str(oid)] = {
                "id": oid,
                "kind": "object",
                "type": "Cell",
                "fields": fields,
            }
    raw: dict[str, Any] = {
        "mainClass": "T6",
        "code": "class T6 {}",
        "steps": [
            {
                "line": 1,
                "method": "main",
                "class": "T6",
                "callStack": [
                    {
                        "method": "main",
                        "class": "T6",
                        "line": 1,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "origin",
                                "type": "Cell",
                                "value": {"ref": 1},
                            },
                            {
                                "name": "corner",
                                "type": "Cell",
                                "value": {"ref": total},
                            },
                        ],
                    }
                ],
                "heap": heap,
            }
        ],
    }
    measured = _measure_single_raw(raw)
    stack_placed, heap_origin_x = layout_base.place_stack_column(
        measured.stack_boxes
    )
    by_id = {b.id: b for b in measured.heap_boxes}
    max_w = max(b.width for b in measured.heap_boxes)
    max_h = max(b.height for b in measured.heap_boxes)
    heap_placed: list[layout.PlacedBox] = []
    for r in range(k):
        for c in range(k):
            box = by_id[f"heap:{r * k + c + 1}"]
            x = heap_origin_x + c * (max_w + layout_base.HEAP_ITEM_GAP_X)
            y = 16.0 + r * (max_h + layout_base.HEAP_ROW_GAP_Y)
            heap_placed.append(layout.PlacedBox(box=box, x=x, y=y))
    return layout.LaidOutDiagram(
        measured=measured,
        stack_boxes=stack_placed,
        heap_boxes=tuple(heap_placed),
    )


def build_t7_narrow_blocked_corridor(
    n: int,
    *,
    layout_name: str = "row-packing",
) -> layout.LaidOutDiagram:
    """T7: 10px baffle wall sealed by OBSTACLE_PAD=6px forcing long detours."""
    _ = layout_name
    pairs = max(3, n // 3)
    baffles = max(4, n - 2 * pairs)
    heap: dict[str, Any] = {}
    for i in range(pairs):
        src_id = i + 1
        dst_id = pairs + i + 1
        heap[str(src_id)] = {
            "id": src_id,
            "kind": "object",
            "type": "Left",
            "fields": [
                {"name": "to", "type": "Right", "value": {"ref": dst_id}}
            ],
        }
        heap[str(dst_id)] = {
            "id": dst_id,
            "kind": "object",
            "type": "Right",
            "fields": [{"name": "v", "type": "int", "value": i}],
        }
    for j in range(baffles):
        bid = 2 * pairs + j + 1
        heap[str(bid)] = {
            "id": bid,
            "kind": "object",
            "type": "Wall",
            "fields": [{"name": "k", "type": "int", "value": j}],
        }
    raw: dict[str, Any] = {
        "mainClass": "T7",
        "code": "class T7 {}",
        "steps": [
            {
                "line": 1,
                "method": "main",
                "class": "T7",
                "callStack": [
                    {
                        "method": "main",
                        "class": "T7",
                        "line": 1,
                        "callId": 1,
                        "locals": [
                            {"name": "l0", "type": "Left", "value": {"ref": 1}},
                        ],
                    }
                ],
                "heap": heap,
            }
        ],
    }
    measured = _measure_single_raw(raw)
    stack_placed, heap_origin_x = layout_base.place_stack_column(
        measured.stack_boxes
    )
    by_id = {b.id: b for b in measured.heap_boxes}
    left_x = heap_origin_x
    wall_x = left_x + 210.0
    right_x = wall_x + 190.0
    heap_placed: list[layout.PlacedBox] = []
    for i in range(pairs):
        sb = by_id[f"heap:{i + 1}"]
        db = by_id[f"heap:{pairs + i + 1}"]
        y = 40.0 + i * (max(sb.height, db.height) + 24.0)
        heap_placed.extend((
            layout.PlacedBox(box=sb, x=left_x, y=y),
            layout.PlacedBox(box=db, x=right_x, y=y),
        ))
    # Wall boxes spaced 10px apart (< 2 * OBSTACLE_PAD = 12px) sealing all gaps.
    wy = 20.0
    for j in range(baffles):
        wb = by_id[f"heap:{2 * pairs + j + 1}"]
        heap_placed.append(layout.PlacedBox(box=wb, x=wall_x, y=wy))
        wy += wb.height + 10.0
    return layout.LaidOutDiagram(
        measured=measured,
        stack_boxes=stack_placed,
        heap_boxes=tuple(heap_placed),
    )


def build_t8_multistep_growing_trace(
    max_boxes: int = 30,
    num_steps: int = 50,
    *,
    layout_name: str = "row-packing",
) -> list[layout.LaidOutDiagram]:
    """T8: Sequential growing multi-step trace using chained ``previous=`` layout."""
    max_boxes = max(6, max_boxes)
    num_steps = max(5, num_steps)
    steps_raw: list[dict[str, Any]] = []
    for s in range(num_steps):
        cur_n = min(
            max_boxes, 5 + (s * (max_boxes - 5)) // max(1, num_steps - 1)
        )
        heap: dict[str, Any] = {}
        for i in range(cur_n):
            oid = i + 1
            nxt = ((i + 1) % cur_n) + 1 if cur_n > 1 else oid
            alt = ((i + s) % cur_n) + 1
            heap[str(oid)] = {
                "id": oid,
                "kind": "object",
                "type": "Item",
                "fields": [
                    {"name": "next", "type": "Item", "value": {"ref": nxt}},
                    {"name": "alt", "type": "Item", "value": {"ref": alt}},
                    {"name": "step", "type": "int", "value": s},
                ],
            }
        steps_raw.append({
            "line": s + 1,
            "method": "main",
            "class": "T8",
            "callStack": [
                {
                    "method": "main",
                    "class": "T8",
                    "line": s + 1,
                    "callId": 1,
                    "locals": [
                        {"name": "head", "type": "Item", "value": {"ref": 1}},
                        {
                            "name": "cur",
                            "type": "Item",
                            "value": {"ref": (s % cur_n) + 1},
                        },
                    ],
                }
            ],
            "heap": heap,
        })
    trace = model.parse_modern_trace({
        "mainClass": "T8",
        "code": "class T8 {}",
        "steps": steps_raw,
    })
    prepared = tuple(
        model.prepare_step(st, model.ModelOptions()) for st in trace.steps
    )
    measured = measure.measure_steps(
        prepared,
        measure.MeasureOptions(),
        themes.default_typography(),
        fonts.default_font_engine(),
    )
    layout_algo = layout.get_layout(layout_name)
    laid: list[layout.LaidOutDiagram] = []
    prev: layout.LaidOutDiagram | None = None
    for m in measured:
        cur_laid = layout_algo.layout(m, previous=prev)
        laid.append(cur_laid)
        prev = cur_laid
    return laid


STRESS_BUILDERS = {
    "T1": build_t1_staggered_irrational_grid,
    "T2": build_t2_bipartite_crossing_curtain,
    "T3": build_t3_massive_same_side_fanin,
    "T4": build_t4_single_container_fanout,
    "T5": build_t5_cyclic_doubly_linked_and_selfrefs,
    "T6": build_t6_dense_2d_matrix,
    "T7": build_t7_narrow_blocked_corridor,
}


# ---------------------------------------------------------------------------
# SVG path parser & geometric invariant oracle (H1-H9, S1-S6)
# ---------------------------------------------------------------------------


def parse_svg_path_commands(
    path_d: str,
) -> tuple[
    list[measure.Point],
    list[tuple[measure.Point, measure.Point, measure.Point]],
]:
    """Parse ``M``/``L``/``Q`` commands into vertices and quadratic curves."""
    tokens = _PATH_TOKEN_RE.findall(path_d)
    pts: list[measure.Point] = []
    quads: list[tuple[measure.Point, measure.Point, measure.Point]] = []
    cur = measure.Point(0.0, 0.0)
    idx = 0
    cmd = ""
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in ("M", "L", "Q"):
            cmd = tok
            idx += 1
            continue
        if cmd in ("M", "L"):
            x, y = float(tokens[idx]), float(tokens[idx + 1])
            idx += 2
            cur = measure.Point(x, y)
            pts.append(cur)
        elif cmd == "Q":
            cx, cy = float(tokens[idx]), float(tokens[idx + 1])
            ex, ey = float(tokens[idx + 2]), float(tokens[idx + 3])
            idx += 4
            ctrl = measure.Point(cx, cy)
            end = measure.Point(ex, ey)
            quads.append((cur, ctrl, end))
            pts.extend((ctrl, end))
            cur = end
        else:
            raise ValueError(f"Unexpected SVG path token {tok!r} in {path_d!r}")
    return pts, quads


@dataclass(frozen=True)
class InvariantReport:
    """Structured counts from the H1-H9 hard + S1-S6 soft invariant oracle."""

    h1_box_hits: int
    h2_curve_clips: int
    h3_approach_violations: int
    h4_shaft_clearance_violations: int
    h4_visual_fusion_overlaps: int
    h5_trunk_violations: int
    h6_bounds_violations: int
    h8_svg_violations: int
    s1_diff_target_crossings: int
    s2_total_bends: int
    s3_micro_jogs: int
    s4_total_length: float
    svg_sha256: str


def evaluate_invariants(
    routed: routing.RoutedDiagram,
    *,
    join_arrows: bool = True,
    render_and_check_svg: bool = True,
) -> InvariantReport:
    """Evaluate H1-H6, H8, and S1-S4 metrics on a ``RoutedDiagram``."""
    diag = routed.laid_out
    all_boxes = diag.all_boxes()
    box_map = diag.box_map()
    valid_conns = [
        c
        for c in diag.measured.connectors
        if c.owner_id in box_map and c.target_id in box_map
    ]

    h1 = 0
    h2 = 0
    h3 = 0
    h5 = 0
    h6 = 0
    h8 = 0
    s2_bends = 0
    s3_micro = 0
    s4_len = 0.0

    # H5: cardinality & join_arrows=False parity
    if len(routed.edges) != len(valid_conns):
        h5 += 1
    if not join_arrows and (
        routed.trunks or any(e.trunk_id is not None for e in routed.edges)
    ):
        h5 += 1

    trunk_map = {t.id: t for t in routed.trunks}
    edges_by_id = {e.port_id: e for e in routed.edges}
    parsed_svg_pts: list[measure.Point] = []
    for trunk in routed.trunks:
        if len(trunk.edge_ids) < 2:
            h5 += 1
        t_parsed, _ = parse_svg_path_commands(trunk.path_d)
        if not t_parsed or not trunk.path_d.startswith("M "):
            h8 += 1
        parsed_svg_pts.extend(t_parsed)
        for eid in trunk.edge_ids:
            edge = edges_by_id.get(eid)
            if (
                edge is None
                or edge.trunk_id != trunk.id
                or edge.is_active != trunk.is_active
            ):
                h5 += 1
        # Check trunk stem against all boxes (H1)
        for i in range(len(trunk.polyline) - 1):
            a, b = trunk.polyline[i], trunk.polyline[i + 1]
            for pb in all_boxes:
                if _geometry.segment_intersects_rect(a, b, pb.bounds, eps=0.25):
                    h1 += 1
        # Check trunk arrowhead tip & perpendicular stem (H3)
        if trunk.arrowhead is not None and len(trunk.polyline) >= 2:
            tgt = box_map[trunk.target_id].body_bounds
            tip = trunk.arrowhead.tip
            on_left = abs(tip.x - tgt.left) <= 1e-3 and (
                tgt.top - 1e-3 <= tip.y <= tgt.bottom + 1e-3
            )
            on_bot = abs(tip.y - tgt.bottom) <= 1e-3 and (
                tgt.left - 1e-3 <= tip.x <= tgt.right + 1e-3
            )
            if not (on_left or on_bot):
                h3 += 1
            p_prev, p_last = trunk.join_point, trunk.polyline[-1]
            seg_len = math.hypot(p_last.x - p_prev.x, p_last.y - p_prev.y)
            if on_left and (
                abs(p_last.y - p_prev.y) > 1e-3 or p_last.x <= p_prev.x
            ):
                h3 += 1
            if on_bot and (
                abs(p_last.x - p_prev.x) > 1e-3 or p_last.y >= p_prev.y
            ):
                h3 += 1
            if seg_len < 11.99:
                h3 += 1

    # Check sibling trunk stagger (H5)
    by_tgt_side: dict[tuple[str, str], list[routing.SharedTrunk]] = {}
    for t in routed.trunks:
        parts = t.id.split(":")
        side = parts[-2] if len(parts) >= 3 else "?"
        by_tgt_side.setdefault((t.target_id, side), []).append(t)
    for (_tid, side), group in by_tgt_side.items():
        if len(group) >= 2:
            coords = (
                [t.join_point.x for t in group]
                if side == "left"
                else [t.join_point.y for t in group]
            )
            coords.sort()
            for a, b in itertools.pairwise(coords):
                if b - a < _geometry.SHAFT_CLEARANCE - 1e-3:
                    h5 += 1

    shaft_segments: list[tuple[measure.Point, measure.Point, str]] = []
    for trunk in routed.trunks:
        for i in range(len(trunk.polyline) - 1):
            shaft_segments.append((
                trunk.polyline[i],
                trunk.polyline[i + 1],
                trunk.target_id,
            ))

    for edge in routed.edges:
        pts = edge.polyline
        s2_bends += max(0, len(pts) - 2)
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            seg_len = abs(b.x - a.x) + abs(b.y - a.y)
            s4_len += seg_len
            is_first = i == 0
            is_last = i == len(pts) - 2
            if not is_first and not is_last:
                if seg_len < 8.0 - 1e-6:
                    s3_micro += 1
                shaft_segments.append((a, b, edge.target_id))
                for pb in all_boxes:
                    if _geometry.segment_intersects_rect(
                        a, b, pb.bounds, eps=0.25
                    ):
                        h1 += 1
            else:
                skip_ids: set[str] = set()
                if is_first:
                    skip_ids.add(edge.owner_id)
                if is_last:
                    skip_ids.add(edge.target_id)
                for pb in all_boxes:
                    if pb.box.id in skip_ids:
                        continue
                    if _geometry.segment_intersects_rect(
                        a, b, pb.bounds, eps=0.25
                    ):
                        h1 += 1

        # Parse SVG path for H2 (curve clips), H5 (branch join), and H6 (bounds)
        parsed_pts, quads = parse_svg_path_commands(edge.path_d)
        if not parsed_pts or not edge.path_d.startswith("M "):
            h8 += 1
        parsed_svg_pts.extend(parsed_pts)
        for p0, p1, p2 in quads:
            for k in range(1, 16):
                t = k / 16.0
                mt = 1.0 - t
                qx = mt * mt * p0.x + 2.0 * mt * t * p1.x + t * t * p2.x
                qy = mt * mt * p0.y + 2.0 * mt * t * p1.y + t * t * p2.y
                qpt = measure.Point(qx, qy)
                for pb in all_boxes:
                    if pb.box.id in (edge.owner_id, edge.target_id):
                        continue
                    if _geometry.point_in_rect(qpt, pb.bounds, eps=0.25):
                        h2 += 1
                        break

        if edge.trunk_id is not None:
            trunk = trunk_map.get(edge.trunk_id)
            if trunk is None:
                h5 += 1
            elif parsed_pts:
                end_pt = parsed_pts[-1]
                stem_start = trunk.polyline[0]
                if (
                    math.hypot(end_pt.x - stem_start.x, end_pt.y - stem_start.y)
                    > 0.1
                ):
                    h5 += 1
        else:
            # Solo H3 check
            if edge.arrowhead is None or len(pts) < 2:
                h3 += 1
            else:
                tgt = box_map[edge.target_id].body_bounds
                tip = edge.arrowhead.tip
                on_left = abs(tip.x - tgt.left) <= 1e-3 and (
                    tgt.top - 1e-3 <= tip.y <= tgt.bottom + 1e-3
                )
                on_bot = abs(tip.y - tgt.bottom) <= 1e-3 and (
                    tgt.left - 1e-3 <= tip.x <= tgt.right + 1e-3
                )
                if not (on_left or on_bot):
                    h3 += 1
                p_prev, p_last = pts[-2], pts[-1]
                if on_left and (
                    abs(p_last.y - p_prev.y) > 1e-3 or p_last.x <= p_prev.x
                ):
                    h3 += 1
                if on_bot and (
                    abs(p_last.x - p_prev.x) > 1e-3 or p_last.y >= p_prev.y
                ):
                    h3 += 1
                if len(pts) >= 3:
                    dx1 = pts[-2].x - pts[-3].x
                    dy1 = pts[-2].y - pts[-3].y
                    dx2 = pts[-1].x - pts[-2].x
                    dy2 = pts[-1].y - pts[-2].y
                    if dx1 * dx2 + dy1 * dy2 < -1e-6:
                        h3 += 1

    # H4 & S1: distinct-target parallel clearance and crossings
    h4_clear = 0
    h4_fusion = 0
    s1_cross = 0
    num_segs = len(shaft_segments)
    for i in range(num_segs):
        a1, a2, tid1 = shaft_segments[i]
        for j in range(i + 1, num_segs):
            b1, b2, tid2 = shaft_segments[j]
            if tid1 == tid2:
                continue
            dist = _geometry.segment_to_segment_distance(a1, a2, b1, b2)
            if _geometry.segments_are_near_parallel(a1, a2, b1, b2):
                if dist < _geometry.SHAFT_CLEARANCE - 0.05:
                    h4_clear += 1
                if dist < 1.0:
                    h4_fusion += 1
            elif dist < 1e-3:
                s1_cross += 1

    # H6: union bounds containment
    union = routing.compute_union_bounds((routed,), padding=4.0)
    if not all(
        math.isfinite(v) for v in (union.x, union.y, union.width, union.height)
    ):
        h6 += 1
    for pb in all_boxes:
        b = pb.bounds
        if (
            b.left < union.left - 1e-6
            or b.right > union.right + 1e-6
            or b.top < union.top - 1e-6
            or b.bottom > union.bottom + 1e-6
        ):
            h6 += 1
    for edge in routed.edges:
        eb = edge.bounds
        if (
            eb.left < union.left - 1e-6
            or eb.right > union.right + 1e-6
            or eb.top < union.top - 1e-6
            or eb.bottom > union.bottom + 1e-6
        ):
            h6 += 1
    for pt in parsed_svg_pts:
        if (
            pt.x < union.left - 1e-6
            or pt.x > union.right + 1e-6
            or pt.y < union.top - 1e-6
            or pt.y > union.bottom + 1e-6
        ):
            h6 += 1

    # H8: SVG XML & structural check
    svg_hash = ""
    if render_and_check_svg:
        svg_text = svg.render_svg(
            routed,
            theme=themes.get_theme("default"),
            canvas_bounds=union,
        )
        svg_hash = hashlib.sha256(svg_text.encode("utf-8")).hexdigest()
        try:
            root = ET.fromstring(svg_text)
        except ET.ParseError:
            h8 += 1
        else:
            conn_layer = root.find(
                f".//{{{SVG_NS}}}g[@data-layer='connectors']"
            )
            if conn_layer is None:
                if routed.edges or routed.trunks:
                    h8 += 1
            else:
                polys = conn_layer.findall(f".//{{{SVG_NS}}}polygon")
                expected_heads = sum(
                    1 for t in routed.trunks if t.arrowhead is not None
                ) + sum(
                    1
                    for e in routed.edges
                    if e.trunk_id is None and e.arrowhead is not None
                )
                if len(polys) != expected_heads:
                    h8 += 1

    return InvariantReport(
        h1_box_hits=h1,
        h2_curve_clips=h2,
        h3_approach_violations=h3,
        h4_shaft_clearance_violations=h4_clear,
        h4_visual_fusion_overlaps=h4_fusion,
        h5_trunk_violations=h5,
        h6_bounds_violations=h6,
        h8_svg_violations=h8,
        s1_diff_target_crossings=s1_cross,
        s2_total_bends=s2_bends,
        s3_micro_jogs=s3_micro,
        s4_total_length=round(s4_len, 2),
        svg_sha256=svg_hash,
    )
