"""Structural-equivalence row-packing layout with post-equalization offset."""

from pycodevis import measure
from pycodevis.layout import _base


class RowPackingLayout:
    """Stack-left / heap-right structural-equivalence row-packing layout.

    Packs structurally equivalent chained heap objects (e.g., linked-list
    nodes) into shared horizontal rows, optionally warm-started from a
    previous step's row assignment, and applies a post-equalization rightward
    offset for cross-row forward pointers.
    """

    @property
    def name(self) -> str:
        """Unique layout adapter identifier."""
        return "row-packing"

    def layout(
        self,
        diagram: measure.MeasuredDiagram,
        *,
        previous: _base.LaidOutDiagram | None = None,
    ) -> _base.LaidOutDiagram:
        """Place stack boxes on the left and pack heap objects into rows.

        Args:
            diagram: Measured diagram geometry.
            previous: Optional prior layout for mental-map row continuity.

        Returns:
            ``LaidOutDiagram`` with non-overlapping coordinates.
        """
        placed_stack, heap_origin_x = _base.place_stack_column(
            diagram.stack_boxes
        )
        heap_by_id = {b.id: b for b in diagram.heap_boxes}
        outgoing: dict[str, list[str]] = {b.id: [] for b in diagram.heap_boxes}
        for port in diagram.connectors:
            if port.owner_id in outgoing and port.target_id in heap_by_id:
                outgoing[port.owner_id].append(port.target_id)

        rows: list[list[str]] = []
        placed_ids: set[str] = set()
        if previous is not None:
            for prev_row in previous.heap_rows:
                retained = [hid for hid in prev_row if hid in heap_by_id]
                if retained:
                    rows.append(retained)
                    placed_ids.update(retained)

        def _find_row(hid: str) -> tuple[int, int] | None:
            for r_idx, row in enumerate(rows):
                if hid in row:
                    return (r_idx, row.index(hid))
            return None

        def _visit(hid: str, current_row: list[str] | None) -> None:
            if hid not in heap_by_id or hid in placed_ids:
                return
            placed_ids.add(hid)
            box = heap_by_id[hid]
            if current_row is not None:
                current_row.append(hid)
                active_row = current_row
            else:
                active_row = [hid]
                rows.append(active_row)

            for child_id in outgoing.get(hid, ()):
                if child_id not in heap_by_id:
                    continue
                child_box = heap_by_id[child_id]
                same_struct = box.struct_signature == child_box.struct_signature
                if child_id in placed_ids:
                    if same_struct and current_row is None:
                        found = _find_row(child_id)
                        if found is not None:
                            f_row_idx, f_col_idx = found
                            if rows[f_row_idx] is not active_row:
                                target_row = rows[f_row_idx]
                                rows.remove(active_row)
                                target_row[f_col_idx:f_col_idx] = active_row
                                active_row = target_row
                    continue
                if same_struct:
                    _visit(child_id, active_row)
                else:
                    _visit(child_id, None)

        # Traverse stack-reachable roots in deterministic order.
        for port in diagram.connectors:
            if port.is_stack:
                _visit(port.target_id, None)
        # Deterministic placement for any remaining heap objects.
        for hb in diagram.heap_boxes:
            _visit(hb.id, None)

        # Compute base x/y coordinates per row.
        row_origin_x: list[float] = [heap_origin_x for _ in rows]
        row_of: dict[str, int] = {}
        x_in_row: dict[str, float] = {}
        for r_idx, row in enumerate(rows):
            offset = 0.0
            for hid in row:
                row_of[hid] = r_idx
                x_in_row[hid] = offset
                offset += heap_by_id[hid].width + _base.HEAP_ITEM_GAP_X

        # Post-equalization deterministic rightward offset for cross-row edges.
        heap_ports = sorted(
            (
                p
                for p in diagram.connectors
                if not p.is_stack
                and p.owner_id in row_of
                and p.target_id in row_of
            ),
            key=lambda p: (row_of[p.owner_id], x_in_row[p.owner_id], p.id),
        )
        for port in heap_ports:
            src_row = row_of[port.owner_id]
            dst_row = row_of[port.target_id]
            if src_row == dst_row:
                continue
            src_right = (
                row_origin_x[src_row]
                + x_in_row[port.owner_id]
                + heap_by_id[port.owner_id].width
            )
            dst_left = row_origin_x[dst_row] + x_in_row[port.target_id]
            min_dst_left = src_right + _base.HEAP_ITEM_GAP_X
            if dst_left < min_dst_left and dst_row > src_row:
                row_origin_x[dst_row] += min_dst_left - dst_left

        placed_heap: list[_base.PlacedBox] = []
        cur_y = _base.STACK_TOP_Y
        for r_idx, row in enumerate(rows):
            row_height = max(heap_by_id[hid].height for hid in row)
            for hid in row:
                box = heap_by_id[hid]
                placed_heap.append(
                    _base.PlacedBox(
                        box=box,
                        x=row_origin_x[r_idx] + x_in_row[hid],
                        y=cur_y,
                    )
                )
            cur_y += row_height + _base.HEAP_ROW_GAP_Y

        return _base.LaidOutDiagram(
            measured=diagram,
            stack_boxes=placed_stack,
            heap_boxes=tuple(placed_heap),
            heap_rows=tuple(tuple(r) for r in rows),
        )


ROW_PACKING_LAYOUT = RowPackingLayout()
_base.register_layout(ROW_PACKING_LAYOUT)
