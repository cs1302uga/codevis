"""Sugiyama-style BFS depth-column layout with cycle-safe barycenter ordering."""

from collections import deque

from pycodevis import measure
from pycodevis.layout import _base


class LayeredLayout:
    """BFS depth-column heap layout with barycenter crossing reduction.

    Assigns heap objects to left-to-right columns by shortest reachability
    depth from statics and stack frames. Cyclic back-edges and self-loops are
    excluded from forward barycenter passes so cycles stay bounded and
    deterministic. Unreachable heap components are packed below the reachable
    subgraph.
    """

    @property
    def name(self) -> str:
        """Unique layout adapter identifier."""
        return "layered"

    def layout(
        self,
        diagram: measure.MeasuredDiagram,
        *,
        previous: _base.LaidOutDiagram | None = None,
    ) -> _base.LaidOutDiagram:
        """Place stack boxes left and heap objects in depth-ordered columns.

        Args:
            diagram: Measured diagram geometry.
            previous: Unused by pure depth-layered placement (accepted to
                satisfy ``LayoutAlgorithm``).

        Returns:
            ``LaidOutDiagram`` with non-overlapping coordinates.
        """
        _ = previous
        placed_stack, heap_origin_x = _base.place_stack_column(
            diagram.stack_boxes
        )
        stack_box_map = {pb.box.id: pb for pb in placed_stack}
        heap_by_id = {b.id: b for b in diagram.heap_boxes}
        heap_order = {b.id: idx for idx, b in enumerate(diagram.heap_boxes)}

        adj: dict[str, list[str]] = {b.id: [] for b in diagram.heap_boxes}
        root_y_hints: dict[str, list[float]] = {}
        for port in diagram.connectors:
            if port.target_id not in heap_by_id:
                continue
            if port.is_stack:
                owner = stack_box_map.get(port.owner_id)
                anchor_y = (
                    owner.y + port.local_anchor.y
                    if owner is not None
                    else _base.STACK_TOP_Y
                )
                root_y_hints.setdefault(port.target_id, []).append(anchor_y)
            elif port.owner_id in adj:
                adj[port.owner_id].append(port.target_id)

        # BFS shortest depth from stack/static roots.
        depth: dict[str, int] = {}
        queue: deque[str] = deque()
        for hid in sorted(root_y_hints, key=lambda k: heap_order[k]):
            depth[hid] = 0
            queue.append(hid)
        while queue:
            cur = queue.popleft()
            next_depth = depth[cur] + 1
            for nxt in adj.get(cur, ()):
                if nxt not in depth:
                    depth[nxt] = next_depth
                    queue.append(nxt)

        # Group reachable nodes into columns by depth.
        layers: dict[int, list[str]] = {}
        for hid, d in depth.items():
            layers.setdefault(d, []).append(hid)

        # Forward-only predecessors (ignoring cycles/back-edges/self-loops).
        fwd_preds: dict[str, list[str]] = {hid: [] for hid in depth}
        for src, targets in adj.items():
            if src not in depth:
                continue
            for dst in targets:
                if dst in depth and depth[dst] > depth[src]:
                    fwd_preds[dst].append(src)

        # Layer 0 sorted by average stack source Y; subsequent layers by
        # barycenter of forward predecessors' Y coordinates.
        placed_heap: list[_base.PlacedBox] = []
        y_center: dict[str, float] = {}
        cur_x = heap_origin_x
        max_reachable_bottom = _base.STACK_TOP_Y

        for layer_idx in sorted(layers):
            nodes = layers[layer_idx]
            if layer_idx == 0:
                nodes.sort(
                    key=lambda hid: (
                        sum(root_y_hints[hid]) / len(root_y_hints[hid]),
                        heap_order[hid],
                    )
                )
            else:

                def _barycenter(hid: str) -> tuple[float, int]:
                    preds = fwd_preds.get(hid, ())
                    if preds:
                        avg = sum(y_center[p] for p in preds) / len(preds)
                        return (avg, heap_order[hid])
                    return (float("inf"), heap_order[hid])

                nodes.sort(key=_barycenter)

            col_width = max(heap_by_id[hid].width for hid in nodes)
            cur_y = _base.STACK_TOP_Y
            for hid in nodes:
                box = heap_by_id[hid]
                pb = _base.PlacedBox(box=box, x=cur_x, y=cur_y)
                placed_heap.append(pb)
                y_center[hid] = pb.bounds.cy
                cur_y = pb.bounds.bottom + _base.HEAP_ROW_GAP_Y
                max_reachable_bottom = max(
                    max_reachable_bottom, pb.bounds.bottom
                )
            cur_x += col_width + _base.HEAP_COLUMN_GAP_X

        # Pack any unreachable heap components deterministically below.
        unreachable = [b.id for b in diagram.heap_boxes if b.id not in depth]
        if unreachable:
            unreach_y = (
                max_reachable_bottom + 2.0 * _base.HEAP_ROW_GAP_Y
                if placed_heap
                else _base.STACK_TOP_Y
            )
            unreach_x = heap_origin_x
            for hid in unreachable:
                box = heap_by_id[hid]
                pb = _base.PlacedBox(box=box, x=unreach_x, y=unreach_y)
                placed_heap.append(pb)
                unreach_x = pb.bounds.right + _base.HEAP_ITEM_GAP_X

        rows = tuple(tuple(layers[idx]) for idx in sorted(layers)) + (
            (tuple(unreachable),) if unreachable else ()
        )
        return _base.LaidOutDiagram(
            measured=diagram,
            stack_boxes=placed_stack,
            heap_boxes=tuple(placed_heap),
            heap_rows=rows,
        )


LAYERED_LAYOUT = LayeredLayout()
_base.register_layout(LAYERED_LAYOUT)
