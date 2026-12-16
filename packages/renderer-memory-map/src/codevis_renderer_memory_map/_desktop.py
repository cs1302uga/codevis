"""Plan desktop memory regions across a trace and paint one observation."""

import collections
import dataclasses
import functools
import math
from collections.abc import Callable
from xml.etree import ElementTree

import codevis_core as core
from PIL import ImageFont

from codevis_renderer_memory_map import _diagram as diagram
from codevis_renderer_memory_map import _svg

_Card = diagram._Card
_MARGIN = 10
_GAP = 12
_MAX_WIDTH = 1216
_COLUMN_GAP = 34


def _caption_height(card: _Card) -> int:
    """Measures the heading above a heap object's outline.

    Args:
        card: Heap object at the current step.

    Returns:
        Height in pixels including the optional detail line.
    """
    return 42 if card.detail else 24


@dataclasses.dataclass
class _Slot:
    """Space reserved for one identity across observations.

    Attributes:
        width: Maximum measured width in pixels.
        height: Maximum body height including its caption.
        cell: Maximum value box width.
        is_packed: Use the smaller cells for nested and reference arrays.
        below: ID directly below an unwrapped array, if any.
        index: Space before the value box in an outer array.
        count: Maximum observed number of elements.
        columns: Number of elements per visual row.
        left_px: Horizontal position of the left edge.
        top_px: Vertical position of the caption.
        kind: Object presentation used for grouping.
        lane: Position within the group of side objects.
        exits: Maximum number of outgoing references.
    """

    width: int = 0
    height: int = 0
    cell: int = 0
    is_packed: bool = False
    below: str | None = None
    index: int = 28
    count: int = 0
    columns: int = 1
    left_px: int = 0
    top_px: int = 0
    kind: str = ""
    lane: int = 0
    exits: int = 0

    def reserve(self, card: _Card, length: Callable[[str], float]) -> None:
        """Expands this slot to accommodate the observed labels and boxes.

        Args:
            card: Current state of the object or call.
            length: Measures text at 14 px in the bundled font.
        """

        def width(text: str, size: int = 14) -> int:
            """Allows for both the native and monospaced font metrics.

            Args:
                text: A single label.
                size: Font size in pixels.

            Returns:
                Width rounded up to a whole pixel.

            Raises:
                LayoutError: The label exceeds the drawing limit.
            """
            if len(text) > 4096:
                raise diagram.LayoutError("Label too long to draw")
            return math.ceil(max(length(text) / 14, len(text) * 0.6) * size)

        self.kind = card.kind
        for line in card.code:
            self.width = max(self.width, width(line) + 20)
        self.count = max(self.count, len(card.rows))
        self.exits = max(self.exits, len(diagram._targets(card)))
        label = 0
        for row in card.rows:
            has_target = row.target is not None
            if card.kind in ("array", "outer"):
                reference_cell = has_target or row.label == "null"
                self.is_packed |= card.kind == "outer" or reference_cell
                value_width = (
                    width(row.label, 13) + 20
                    if has_target
                    else width(row.label) + 12
                )
                self.cell = max(
                    self.cell,
                    value_width,
                    56 if reference_cell else 30,
                    width(row.name, 12) + 8,
                )
            else:
                self.cell = max(
                    self.cell,
                    width(row.label, 13) + 22
                    if has_target
                    else width(row.label) + 14,
                    54 if has_target else 34,
                )
            label = max(
                label,
                width(row.name, 12 if card.kind == "outer" else 14),
                width(row.declared, 12),
            )
        if card.kind in ("frame", "static"):
            self.width = max(
                self.width, width(card.title) + 20, label + self.cell + 29
            )
            self.height = max(
                self.height,
                (45 if card.kind == "frame" else 32) + 42 * self.count,
            )
        else:
            self.width = max(
                self.width,
                width(card.title, 13) + 6,
                width(card.detail, 12) + 6,
            )
            if card.kind == "array":
                self.width = max(self.width, self.cell + 16)
            elif card.kind == "outer":
                self.index = max(self.index, label + 20)
                self.width = max(self.width, self.index + self.cell + 11)
            elif card.kind == "string":
                self.width = max(self.width, self.cell + 14)
            else:
                self.width = max(self.width, label + self.cell + 29, 86)
                body = 42 * len(card.rows) + card.code_height
                self.height = max(
                    self.height, _caption_height(card) + (body or 42)
                )

    @property
    def band_height(self) -> int:
        """Height of a horizontal array row including its exit lanes."""
        return (56 if self.is_packed else 58) + 10 * min(
            self.exits, self.columns
        )

    @property
    def single_row(self) -> bool:
        """Whether an array can send its first arrow directly down and left."""
        return (
            self.kind == "array"
            and self.is_packed
            and self.count <= self.columns
        )

    def fit(self, available: int, *, is_side_card: bool = False) -> None:
        """Wraps array cells before falling back to horizontal scrolling.

        Args:
            available: Maximum preferred width of the object in pixels.
            is_side_card: Whether the slot sits beside its parent.
        """
        if self.kind == "array":
            if not self.is_packed:
                self.cell = max(34, self.cell + 2)
            # Keep room for captions and arrow lanes even when a short
            # outline occupies only part of its slot.
            pitch = max(40, self.cell + 8) if self.is_packed else self.cell + 6
            self.columns = max(1, min(self.count, (available - 10) // pitch))
            if self.count:
                self.width = max(self.width, 10 + self.columns * pitch)
            if self.single_row and not is_side_card:
                # Two exits can turn in opposite directions in the gap
                # below the outline. Reserve a lane for each extra turn.
                self.height = 42 + 56 + 15 + 10 * max(0, self.exits - 2)
            else:
                bands = max(1, math.ceil(self.count / self.columns))
                self.height = 42 + bands * (
                    58 + 10 * min(self.exits, self.columns)
                )
        elif self.kind == "string":
            self.height = 82
        elif self.kind == "outer":
            self.height = 42 + max(1, self.count) * 36


def _calls(step: core.Snapshot) -> list[str]:
    """Lists invocation IDs in the same order as the visible frames.

    Args:
        step: Snapshot to inspect.

    Returns:
        Calls in thread order, newest first in each thread.
    """
    return [f.id for t in step.threads for f in reversed(t.frames)]


class _Plan:
    """Trace-wide geometry only. Values and connectors come from one step.

    Attributes:
        frames: Shared width and reserved height for each invocation.
        width: Common frame width.
        static: Space at the top of the heap for class fields.
        heap: Stable slots keyed by trace identity.
        side: Singly attached strings and array rows by target ID.
        beside: Lower access lane for groups in a second column.
        outside: Right-hand lanes for indirect references.
        has_collections: Whether a set or map needs wider routing gaps.
        divider: Horizontal coordinate separating the two regions.
        left: First heap column.
        right: Rightmost object edge before routing.
        bottom: Last reserved vertical pixel.
    """

    def __init__(
        self, trace: core.Trace, top: int, selected: core.Snapshot, limit: int
    ) -> None:
        """Measures slots once in observation order for this drawing.

        Args:
            trace: All recorded steps, in execution order.
            top: Space above each region in pixels.
            selected: Observation whose calls need coordinates.
            limit: Preferred width of the complete drawing in CSS pixels.
        """
        font = ImageFont.truetype(str(diagram.FONT), 14)
        length = functools.cache(font.getlength)
        self.frames: dict[str, _Slot] = collections.defaultdict(_Slot)
        self.static = _Slot()
        self.has_collections = False
        self.heap: dict[str, _Slot] = {}
        owners: dict[str, set[str]] = collections.defaultdict(set)
        roots: set[str] = set()
        static_refs: set[str] = set()
        links: dict[str, set[str]] = collections.defaultdict(set)
        order: list[str] = []
        startup = diagram._startup_array(trace.steps[0])
        gap = 54
        for step in trace.steps:
            stack, heap = diagram._cards(step, startup)
            if step.statics:
                static = stack.pop(0)
                self.static.reserve(static, length)
                static_refs.update(diagram._targets(static))
            targets = set()
            for key, card in zip(_calls(step), stack, strict=True):
                self.frames[key].reserve(card, length)
                targets.update(diagram._targets(card))
            gap = max(gap, 44 + 12 * len(targets))
            roots.update(targets)
            previous = self.heap.keys() & heap.keys()
            for key, card in heap.items():
                if card.collection:
                    self.has_collections = True
                refs = diagram._targets(card)
                if key not in self.heap:
                    self.heap[key] = _Slot()
                    # A new list head precedes its old tail. Existing nodes
                    # never exchange positions when a link is reassigned.
                    following = next(
                        (
                            r
                            for r in refs
                            if r in previous
                            and step.objects[r].type_name
                            == step.objects[key].type_name
                        ),
                        None,
                    )
                    if following is None:
                        order.append(key)
                    else:
                        order.insert(order.index(following), key)
                self.heap[key].reserve(card, length)
                links[key].update(refs)
                for target in refs:
                    owners[target].add(key)

        roots.update(static_refs)
        for key, parents in owners.items():
            if self.heap[key].kind == "array" and any(
                self.heap[parent].kind == "outer" for parent in parents
            ):
                self.heap[key].is_packed = True

        self.width = max([168, *(f.width for f in self.frames.values())])
        self.left = _MARGIN + self.width + gap
        self.divider = self.left - 22
        # Measure simultaneous calls. A large constructor and a later
        # nested call at the same depth do not occupy the stack together.
        height = 0
        for snapshot in trace.steps:
            extent = 0
            for key in reversed(_calls(snapshot)):
                frame = self.frames[key]
                extent += frame.height + _GAP
                if snapshot is selected:
                    frame.top_px = extent
            height = max(height, extent)
        self.bottom = top + max(36, height - _GAP)
        for frame in self.frames.values():
            frame.left_px, frame.top_px, frame.width = (
                _MARGIN,
                top + height - frame.top_px,
                self.width,
            )
        self.static.left_px, self.static.top_px = self.left, top
        self.right = self.left + max(166, self.static.width)
        self.side: dict[str, str] = {}
        self.beside: dict[str, int] = {}
        self.outside: dict[str, int] = {}
        start = top + (self.static.height + 18 if self.static.height else 0)
        self.bottom = max(self.bottom, top + self.static.height)
        self._place_heap(
            start,
            limit - self.left - _MARGIN,
            order,
            links,
            owners,
            roots,
            static_refs,
        )

    def _place_heap(
        self,
        row_y: int,
        available: int,
        order: list[str],
        links: dict[str, set[str]],
        owners: dict[str, set[str]],
        roots: set[str],
        static_refs: set[str],
    ) -> None:
        """Fits leaves, then packs neighboring groups in observation order.

        Args:
            row_y: First free position below the class fields.
            available: Width remaining after the stack, gutter and margins.
            order: Stable object order for the entire trace.
            links: Outgoing targets by object ID.
            owners: Source objects by target ID.
            roots: Objects referenced by frames or static fields.
            static_refs: Objects requiring access from the class fields.
        """
        children: dict[str, list[str]] = collections.defaultdict(list)
        # Attach only unambiguous leaves. Reserve a lane for temporary aliases.
        for key in order:
            slot = self.heap[key]
            if len(owners[key]) != 1 or (
                key in roots and slot.kind != "string"
            ):
                continue
            parent = next(iter(owners[key]))
            owner = self.heap[parent]
            if (owner.kind, slot.kind) not in (
                ("object", "string"),
                ("outer", "array"),
            ):
                continue
            if (
                owner.width + 44 + slot.width <= available
                and len(children[parent]) < 3
            ):
                self.side[key] = parent
                children[parent].append(key)

        primary = [k for k in order if k not in self.side]
        # Reserve exit lanes before wrapping. A record with a side string
        # uses its own local gutter for the other fields.
        indirect = static_refs.copy()
        for key, targets in links.items():
            if not children.get(key):
                indirect.update(targets)
        indirect.difference_update(self.side)
        exits = [k for k in primary if k in indirect]
        space = available - (4 + 10 * len(exits) if exits else 0)
        spans = {}
        heights = {}
        for key in primary:
            primary_slot = self.heap[key]
            primary_slot.fit(space)
            siblings = [self.heap[k] for k in children[key]]
            spans[key] = primary_slot.width
            heights[key] = primary_slot.height
            if siblings:
                offset = primary_slot.width + 44
                cell = max(s.cell for s in siblings)
                for rank, side in enumerate(siblings):
                    side.cell = cell
                    side.lane = rank
                    side.fit(space - offset, is_side_card=True)
                spans[key] = offset + max(s.width for s in siblings)
                heights[key] = max(
                    primary_slot.height,
                    sum(s.height + 10 for s in siblings) - 10,
                )

        direct = set()
        previous = None
        primary_index = 0
        while primary_index < len(primary):
            key = primary[primary_index]
            primary_slot = self.heap[key]
            if previous is not None:
                self.heap[previous].below = key
            row = [key]
            if primary_index + 1 < len(primary):
                other = primary[primary_index + 1]
                if self._pair(
                    key, other, previous, children, links, owners, static_refs
                ):
                    local = {other}
                    if previous is not None:
                        local.add(key)
                    remaining = len(exits) - len(local & indirect)
                    margin = 4 + 10 * remaining if remaining else 0
                    if (
                        spans[key] + _COLUMN_GAP + spans[other] + margin
                        <= available
                    ):
                        row.append(other)
                        direct.update(local)

            # A constructor can expose strings before their owning record
            # is stored in the array. Keep their approach lanes clear.
            row_y += max(
                (
                    10 * len(children[k])
                    for k in row
                    if any(c in roots for c in children[k])
                ),
                default=0,
            )
            bottom = row_y + max(heights[k] for k in row)
            column_x = self.left
            for card_key in row:
                current_slot = self.heap[card_key]
                current_slot.left_px, current_slot.top_px = column_x, row_y
                if card_key != key:
                    self.beside[card_key] = bottom + 10
                side_y = row_y
                for child in children[card_key]:
                    side = self.heap[child]
                    side.left_px, side.top_px = (
                        column_x + current_slot.width + 44,
                        side_y,
                    )
                    side_y += side.height + 10
                self.right = max(self.right, column_x + spans[card_key])
                column_x += spans[card_key] + _COLUMN_GAP
            self.bottom = max(self.bottom, bottom + (10 if len(row) > 1 else 0))
            previous = key if primary_slot.single_row else None
            row_y = bottom + (5 if primary_slot.single_row else 22)
            primary_index += len(row)
        # Spread shared routes into spare space without forcing a wider view.
        routed = [key for key in exits if key not in direct]
        pitch = 10
        if self.has_collections and len(routed) > 1:
            room = self.left + available - self.right - 14
            pitch = max(10, min(14, room // (len(routed) - 1)))
        self.outside = {
            key: self.right + 14 + pitch * rank
            for rank, key in enumerate(routed)
        }

    def _pair(
        self,
        left: str,
        right: str,
        previous: str | None,
        children: dict[str, list[str]],
        links: dict[str, set[str]],
        owners: dict[str, set[str]],
        static_refs: set[str],
    ) -> bool:
        """Checks whether two adjacent groups have clear entry paths.

        Args:
            left: First primary object in observation order.
            right: Its immediate neighbor.
            previous: Single-row array immediately above, if any.
            children: Side slots for each primary object.
            links: Outgoing references observed across the trace.
            owners: All observed incoming heap references.
            static_refs: Targets reached directly from class fields.

        Returns:
            Whether both groups can share a row without a back edge.
        """
        left_slot, right_slot = self.heap[left], self.heap[right]
        if right in static_refs or (owners[left] and previous is None):
            return False
        if links[left] != set(children[left]) or links[right] != set(
            children[right]
        ):
            return False
        if left_slot.kind == "object" and right_slot.kind == "object":
            return (
                previous is not None
                and self.heap[previous].count == 2
                and links[previous] == {left, right}
                and owners[left] == owners[right] == {previous}
                and left not in static_refs
            )
        if left_slot.kind != "outer" or previous is not None:
            return False
        rows = children[left]
        if right_slot.kind == "outer":
            return (
                bool(rows and children[right])
                and not owners[right]
                and all(not links[k] for k in rows + children[right])
            )
        return (
            right_slot.kind == "object"
            and len(owners[right]) > 1
            and owners[right].issubset(rows)
            and all(
                links[k] <= {right}
                and self.heap[k].exits <= 1
                and self.heap[k].single_row
                for k in rows
            )
        )


def _paint(
    canvas: _svg.Canvas, card: _Card, slot: _Slot
) -> list[tuple[int, int, str]]:
    """Draws one visible card and returns the outgoing reference dots.

    Args:
        canvas: The selected theme and SVG surface.
        card: Only the selected step's observations.
        slot: Space assigned by the layout.

    Returns:
        Dot coordinates and target identities in display order.
    """
    card_x, card_y, card_width = slot.left_px, slot.top_px, slot.width
    kind = card.kind
    if kind == "frame":
        is_waiting = card.detail == "waiting"
        edge = canvas.wait_edge if is_waiting else canvas.edge
        height = 45 + 42 * len(card.rows)
        canvas.rect(
            card_x,
            card_y,
            card_width,
            height,
            canvas.paper if is_waiting else canvas.frame,
        )
        canvas.path(
            f"M{card_x} {card_y + height}V{card_y}"
            f"H{card_x + card_width}V{card_y + height}",
            edge,
        )
        if not is_waiting:
            canvas.path(f"M{card_x + 1} {card_y}v{height}", canvas.heading, 3)
        canvas.text(
            card_x + 10,
            card_y + 21,
            card.title,
            color=canvas.muted if is_waiting else canvas.ink,
            is_bold=not is_waiting,
        )
        canvas.text(
            card_x + 10,
            card_y + 39,
            card.detail,
            12,
            color=canvas.muted if is_waiting else canvas.heading,
            is_bold=not is_waiting,
        )
        card_y += 45
    elif kind == "static":
        height = 32 + 42 * len(card.rows)
        canvas.rect(
            card_x, card_y, card_width, height, canvas.paper, canvas.edge, 4
        )
        canvas.rect(card_x + 1, card_y + 1, card_width - 2, 28, canvas.band)
        canvas.text(
            card_x + 10,
            card_y + 20,
            card.title,
            is_bold=True,
            color=canvas.heading,
        )
        card_y += 32
    else:
        card_y += _caption_height(card)
        canvas.text(
            card_x + 1,
            card_y - (23 if card.detail else 7),
            card.title,
            13,
            is_bold=True,
            color=canvas.heading,
        )
        if card.detail:
            canvas.text(
                card_x + 1, card_y - 7, card.detail, 12, color=canvas.muted
            )
        body = 42 * len(card.rows)
        if kind == "outer":
            body = 8 + 32 * len(card.rows)
            card_width = slot.index + slot.cell + 11
        if kind == "array":
            bands = math.ceil(len(card.rows) / slot.columns)
            body = bands * slot.band_height - 10 * min(slot.exits, slot.columns)
            if slot.is_packed:
                card_width = (
                    8 + min(slot.columns, len(card.rows)) * (slot.cell + 8)
                    if bands
                    else 46
                )
        canvas.rect(
            card_x,
            card_y,
            card_width,
            max(18, body + card.code_height),
            canvas.paper,
            canvas.edge,
            4,
        )
        if card.code:
            card.paint_code(canvas, card_x, card_y + body, card_width)
    dots = []
    for row_index, binding in enumerate(card.rows):
        mid = card_y + 21 + row_index * 42
        if card.collection == "map" and row_index and row_index % 2 == 0:
            canvas.path(
                f"M{card_x + 8} {mid - 21}h{card_width - 16}", canvas.edge, 0.6
            )
        cell = slot.cell
        left = card_x + card_width - cell - 10
        if kind == "array":
            band, col = divmod(row_index, slot.columns)
            mid = (
                card_y
                + (36 if slot.is_packed else 38)
                + band * slot.band_height
            )
            left = card_x + 8 + col * (cell + (8 if slot.is_packed else 6))
            canvas.text(
                left + cell // 2,
                mid - 18,
                binding.name,
                12,
                is_centered=True,
                color=canvas.heading,
            )
        elif kind == "string":
            left, cell = card_x + 7, card_width - 14
        elif binding.declared:
            canvas.text(
                left - 9,
                mid - 5,
                binding.declared,
                12,
                color=canvas.muted,
                is_end_aligned=True,
            )
            canvas.text(left - 9, mid + 11, binding.name, is_end_aligned=True)
        else:
            if kind == "outer":
                mid = card_y + 20 + 32 * row_index
                left = card_x + slot.index
            canvas.text(
                left - (10 if kind == "outer" else 9),
                mid + (4 if kind == "outer" else 5),
                binding.name,
                12 if kind == "outer" else 14,
                is_end_aligned=True,
            )
        has_target = binding.target is not None
        cell_height = (
            24 if slot.is_packed else 26 if kind in ("array", "string") else 32
        )
        canvas.rect(
            left,
            mid - cell_height // 2,
            cell,
            cell_height,
            canvas.cell,
            canvas.blue if has_target else canvas.edge,
            3,
        )
        canvas.text(
            left + cell // 2 - (5 if has_target else 0),
            mid + (4 if slot.is_packed and has_target else 5),
            binding.label,
            13 if has_target else 14,
            is_centered=True,
        )
        if binding.target is not None:
            dots.append(
                (
                    left + cell - (7 if slot.is_packed else 8),
                    mid,
                    binding.target,
                )
            )
    return dots


def draw(
    trace: core.Trace, step: int, theme: str, warning: str, width: int | None
) -> str:
    """Draws a desktop view at a fixed divider for this trace.

    Args:
        trace: Validated Java trace.
        step: One-based position.
        theme: Selected palette.
        warning: Run-level safeguard text, empty on success.
        width: Host budget in CSS pixels, or None for the default.

    Returns:
        Standalone SVG markup before embedding the font.

    Raises:
        LayoutError: A value or drawing exceeds the layout limits.
        OSError: The font could not be opened.
    """
    state = trace.snapshot(step)
    frames, heap = diagram._cards(state, diagram._startup_array(trace.steps[0]))
    static = frames.pop(0) if state.statics else None
    for frame in frames:
        if frame.detail != "waiting":
            frame.detail = "executing"
    notice = diagram._text(warning)
    if len(notice) > 4096:
        raise diagram.LayoutError("Warning too long to draw")
    is_final = step == len(trace.steps)
    terminal = diagram._bounds_notice(trace) if notice else []
    details = terminal if is_final else []
    if not is_final and trace.guest_outcome.kind == "uncaught_exception":
        notice = "Incomplete run / uncaught exception"
        if trace.stop_reason:
            notice += " / " + diagram._text(trace.stop_reason.replace("_", " "))
    lines = (
        ["Incomplete run", *details] if details else [notice] if notice else []
    )
    if details and frames:
        frames[0].detail = "stopped"
    top = 33 + (
        10 + 20 * (1 + len(terminal) if terminal else len(lines))
        if lines
        else 0
    )
    plan = _Plan(trace, top + 32, state, min(width or _MAX_WIDTH, _MAX_WIDTH))
    roots = list(
        dict.fromkeys(k for f in reversed(frames) for k in diagram._targets(f))
    )
    lanes = {k: plan.left - 34 - 12 * i for i, k in enumerate(roots)}
    width = (
        max(
            [
                plan.right,
                *plan.outside.values(),
                *(math.ceil(len(line) * 8.4) + 10 for line in lines),
            ]
        )
        + _MARGIN
    )
    height = plan.bottom + _MARGIN
    if width > 16384 or height > 16384 or width * height > 32_000_000:
        raise diagram.LayoutError("Memory map exceeds the image size limit")
    description = [notice, *details] if notice else []
    description += [
        "Stack memory.",
        *(f.describe() for f in frames),
        "Heap memory.",
    ]
    if static:
        description.append(static.describe())
    description.extend(card.describe() for card in heap.values())
    title = f"Java memory map, step {step}" + (f" — {notice}" if notice else "")
    canvas = _svg.Canvas(
        width, height, theme == "dark", title, " ".join(description)
    )
    canvas.text(_MARGIN, 20, f"Step {step}", 12, color=canvas.muted)
    for line_index, line in enumerate(lines):
        canvas.text(
            _MARGIN,
            45 + line_index * 20,
            line,
            color=canvas.warning,
            is_bold=True,
        )
    for region_x, region_width, label in (
        (_MARGIN, plan.width, "Stack memory"),
        (plan.left, plan.right - plan.left, "Heap memory"),
    ):
        canvas.rect(region_x, top, region_width, 24, canvas.band, radius=3)
        canvas.text(
            region_x + region_width // 2,
            top + 17,
            label,
            is_bold=True,
            is_centered=True,
            color=canvas.heading,
        )
    if not frames:
        canvas.text(
            _MARGIN, top + 53, "No recorded entries", color=canvas.muted
        )
    if not heap and not static:
        canvas.text(
            plan.left, top + 53, "No visible objects", color=canvas.muted
        )

    paths: dict[str, list[_svg.Arrow]] = collections.defaultdict(list)
    crossings = set()
    cards = [
        (f, plan.frames[key])
        for key, f in zip(_calls(state), frames, strict=True)
    ]
    if static:
        cards.append((static, plan.static))
    cards.extend((card, plan.heap[key]) for key, card in heap.items())
    for card, slot in cards:
        origins = _paint(canvas, card, slot)
        turns: dict[int, int] = collections.defaultdict(int)
        for region_x, origin_y, key in origins:
            target = plan.heap[key]
            end = target.top_px + _caption_height(heap[key]) + 10
            if key in plan.side:
                parent = plan.heap[plan.side[key]]
                lane = target.left_px - 16 - 8 * target.lane
                bends = f"H{lane} V{end}"
                if card.kind in ("frame", "static"):
                    approach = parent.top_px - 10 - 10 * target.lane
                    if card.kind == "frame":
                        crossings.add(approach)
                        entry = lanes[key]
                    else:
                        entry = plan.right + 10
                    bends = f"H{entry} V{approach} " + bends
            elif key in plan.beside:
                lane = target.left_px - 18
                if card.kind == "frame":
                    approach = plan.beside[key]
                    crossings.add(approach)
                    bends = f"H{lanes[key]} V{approach} H{lane} V{end}"
                else:
                    # If elements swap, the left dot must turn right
                    # before the right dot turns left.
                    drop = 25 if region_x == origins[0][0] else 35
                    bends = f"V{origin_y + drop} H{lane} V{end}"
            elif card.kind == "frame":
                bends = f"H{lanes[key]} V{end}"
                crossings.add(end)
            elif not turns and slot.below == key:
                bends = f"V{origin_y + 35} H{plan.left - 11} V{end}"
                turns[origin_y] += 1
            else:
                # Leave the record before reaching its attached strings.
                lane = plan.outside.get(key, slot.left_px + slot.width + 10)
                bends = ""
                if card.kind == "array":
                    bends = f"V{origin_y + 25 + 10 * turns[origin_y]} "
                    turns[origin_y] += 1
                approach = target.top_px - 10
                bends += f"H{lane} V{approach} H{plan.left - 11} V{end}"
            paths[key].append(
                _svg.Arrow(
                    region_x, origin_y, bends, target.left_px, end, "left"
                )
            )
    canvas.divider(plan.divider, top, plan.bottom, crossings, is_vertical=True)
    canvas.arrows(paths, is_wide=plan.has_collections)
    return ElementTree.tostring(canvas.root, encoding="unicode")
