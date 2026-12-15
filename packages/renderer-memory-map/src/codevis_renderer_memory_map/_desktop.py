"""Plan desktop memory regions across a trace and paint one observation."""

import dataclasses
import math
from collections import defaultdict
from collections.abc import Callable
from functools import cache
from xml.etree import ElementTree

import codevis_core as core
from PIL import ImageFont

from codevis_renderer_memory_map import _diagram as diagram
from codevis_renderer_memory_map._svg import Arrow, Canvas

_Card = diagram._Card
_MARGIN = 10
_GAP = 12
_BOOK = 640


@dataclasses.dataclass
class _Slot:
    """Space reserved for one identity across observations.

    Attributes:
        width: Maximum measured width in pixels.
        height: Maximum body height including its caption.
        cell: Maximum value box width.
        count: Maximum observed number of elements.
        columns: Number of elements per visual row.
        x: Horizontal position of the left edge.
        y: Vertical position of the caption.
        kind: Object presentation used for grouping.
        lane: Position within the group of side objects.
        exits: Maximum number of outgoing references.
    """

    width: int = 0
    height: int = 0
    cell: int = 0
    count: int = 0
    columns: int = 1
    x: int = 0
    y: int = 0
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
        self.count = max(self.count, len(card.rows))
        self.exits = max(self.exits, len(diagram._targets(card)))
        label = 0
        for row in card.rows:
            ref = row.target is not None
            self.cell = max(
                self.cell,
                width("@" + row.value, 13) + 22
                if ref
                else width(row.value) + 14,
                54 if ref else 34,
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
            elif card.kind == "string":
                self.width = max(self.width, self.cell + 14)
            else:
                self.width = max(self.width, label + self.cell + 29, 86)

    def fit(self, available: int) -> None:
        """Wraps array cells before falling back to horizontal scrolling.

        Args:
            available: Maximum preferred width of the object in pixels.
        """
        if self.kind == "array":
            self.columns = max(
                1, min(self.count, (available - 10) // (self.cell + 6))
            )
            if self.count:
                self.width = max(
                    self.width, 10 + self.columns * (self.cell + 6)
                )
            # Each reference leaves below its cell before turning outward.
            self.height = 42 + max(1, math.ceil(self.count / self.columns)) * (
                58 + 10 * min(self.exits, self.columns)
            )
        elif self.kind == "string":
            self.height = 82
        else:
            self.height = (42 if self.kind == "outer" else 24) + max(
                1, self.count
            ) * (36 if self.kind == "outer" else 42)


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
        divider: Horizontal coordinate separating the two regions.
        left: First heap column.
        right: Rightmost object edge before routing.
        bottom: Last reserved vertical pixel.
    """

    def __init__(
        self, trace: core.Trace, top: int, selected: core.Snapshot
    ) -> None:
        """Measures slots once in observation order for this drawing.

        Args:
            trace: All recorded steps, in execution order.
            top: Space above each region in pixels.
            selected: Observation whose calls need coordinates.
        """
        font = ImageFont.truetype(str(diagram.FONT), 14)
        length = cache(font.getlength)
        self.frames: dict[str, _Slot] = defaultdict(_Slot)
        self.static = _Slot()
        self.heap: dict[str, _Slot] = {}
        owners: dict[str, set[str]] = defaultdict(set)
        roots: set[str] = set()
        order: list[str] = []
        startup = diagram._startup_array(trace.steps[0])
        gap = 54
        for step in trace.steps:
            stack, heap = diagram._cards(step, startup)
            if step.statics:
                static = stack.pop(0)
                self.static.reserve(static, length)
                roots.update(diagram._targets(static))
            targets = set()
            for key, card in zip(_calls(step), stack, strict=True):
                self.frames[key].reserve(card, length)
                targets.update(diagram._targets(card))
            gap = max(gap, 44 + 12 * len(targets))
            roots.update(targets)
            previous = self.heap.keys() & heap.keys()
            for key, card in heap.items():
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
                for target in refs:
                    owners[target].add(key)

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
                    frame.y = extent
            height = max(height, extent)
        self.bottom = top + max(36, height - _GAP)
        for frame in self.frames.values():
            frame.x, frame.y, frame.width = (
                _MARGIN,
                top + height - frame.y,
                self.width,
            )
        self.static.x, self.static.y = self.left, top
        self.right = self.left + max(166, self.static.width)
        self.side: dict[str, str] = {}
        children: dict[str, list[str]] = defaultdict(list)
        # Attach only unambiguous leaves. Reserve a lane for temporary aliases.
        available = _BOOK - self.left - 36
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

        y = top + (self.static.height + 18 if self.static.height else 0)
        for key in order:
            if key in self.side:
                continue
            obj = self.heap[key]
            obj.fit(available)
            if any(c in roots for c in children[key]):
                y += 10 * len(children[key])
            obj.x, obj.y = self.left, y
            self.right = max(self.right, obj.x + obj.width)
            end = y + obj.height
            siblings = children[key]
            if siblings:
                x = self.left + obj.width + 44
                cell = max(self.heap[k].cell for k in siblings)
                for rank, child in enumerate(siblings):
                    side = self.heap[child]
                    side.cell = cell
                    side.lane = rank
                    side.fit(available - (x - self.left))
                    side.x, side.y = x, y
                    self.right = max(self.right, x + side.width)
                    y += side.height + 10
                end = max(end, y - 10)
            y = end + 22
        self.bottom = max(self.bottom, y - 22, top + self.static.height)


def _paint(c: Canvas, card: _Card, s: _Slot) -> list[tuple[int, int, str]]:
    """Draws one visible card and returns the outgoing reference dots.

    Args:
        c: The selected theme and SVG surface.
        card: Only the selected step's observations.
        s: Space assigned by the layout.

    Returns:
        Dot coordinates and target identities in display order.
    """
    x, y, w = s.x, s.y, s.width
    kind = card.kind
    if kind == "frame":
        waiting = card.detail == "waiting"
        edge = c.wait_edge if waiting else c.edge
        height = 45 + 42 * len(card.rows)
        c.rect(x, y, w, height, c.paper if waiting else c.frame)
        c.path(f"M{x} {y + height}V{y}H{x + w}V{y + height}", edge)
        if not waiting:
            c.path(f"M{x + 1} {y}v{height}", c.heading, 3)
        c.text(
            x + 10,
            y + 21,
            card.title,
            color=c.muted if waiting else c.ink,
            bold=not waiting,
        )
        c.text(
            x + 10,
            y + 39,
            card.detail,
            12,
            color=c.muted if waiting else c.heading,
            bold=not waiting,
        )
        y += 45
    elif kind == "static":
        height = 32 + 42 * len(card.rows)
        c.rect(x, y, w, height, c.paper, c.edge, 4)
        c.rect(x + 1, y + 1, w - 2, 28, c.band)
        c.text(x + 10, y + 20, card.title, bold=True, color=c.heading)
        y += 32
    else:
        y += 42 if card.detail else 24
        c.text(
            x + 1,
            y - (23 if card.detail else 7),
            card.title,
            13,
            bold=True,
            color=c.heading,
        )
        if card.detail:
            c.text(x + 1, y - 7, card.detail, 12, color=c.muted)
        body = 42 * len(card.rows)
        if kind == "outer":
            body = 36 * len(card.rows)
        if kind == "array":
            bands = math.ceil(len(card.rows) / s.columns)
            body = bands * 58 + max(0, bands - 1) * 10 * min(s.exits, s.columns)
        c.rect(x, y, w, max(18, body), c.paper, c.edge, 4)
    dots = []
    for i, r in enumerate(card.rows):
        mid = y + 21 + i * 42
        cell = s.cell
        left = x + w - cell - 10
        if kind == "array":
            band, col = divmod(i, s.columns)
            mid = y + 38 + band * (58 + 10 * min(s.exits, s.columns))
            left = x + 8 + col * (cell + 6)
            c.text(
                left + cell // 2,
                mid - 18,
                r.name,
                12,
                center=True,
                color=c.heading,
            )
        elif kind == "string":
            left, cell = x + 7, w - 14
        elif r.declared:
            c.text(left - 9, mid - 5, r.declared, 12, color=c.muted, end=True)
            c.text(left - 9, mid + 11, r.name, end=True)
        else:
            if kind == "outer":
                mid = y + 18 + 36 * i
            c.text(
                left - 9,
                mid + 5,
                r.name,
                12 if kind == "outer" else 14,
                end=True,
            )
        ref = r.target is not None
        h = 26 if kind in ("array", "outer", "string") else 32
        c.rect(
            left, mid - h // 2, cell, h, c.cell, c.blue if ref else c.edge, 3
        )
        c.text(
            left + cell // 2 - (5 if ref else 0),
            mid + 5,
            "@" + r.value if ref else r.value,
            13 if ref else 14,
            center=True,
        )
        if r.target is not None:
            dots.append((left + cell - 8, mid, r.target))
    return dots


def draw(trace: core.Trace, step: int, theme: str, warning: str) -> str:
    """Draws a desktop view at a fixed divider for this trace.

    Args:
        trace: Validated Java trace.
        step: One-based position.
        theme: Selected palette.
        warning: Run-level safeguard text, empty on success.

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
    final = step == len(trace.steps)
    terminal = diagram._bounds_notice(trace) if notice else []
    details = terminal if final else []
    if not final and trace.guest_outcome.kind == "uncaught_exception":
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
    plan = _Plan(trace, top + 32, state)
    roots = list(
        dict.fromkeys(k for f in reversed(frames) for k in diagram._targets(f))
    )
    lanes = {k: plan.left - 34 - 12 * i for i, k in enumerate(roots)}
    outside: dict[str, int] = {}
    for source in [*heap.values(), *([static] if static else [])]:
        for key in diagram._targets(source):
            if key not in plan.side:
                outside.setdefault(key, plan.right + 14 + 10 * len(outside))
    width = (
        max(
            [
                plan.right,
                *outside.values(),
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
    c = Canvas(width, height, theme == "dark", title, " ".join(description))
    c.text(_MARGIN, 20, f"Step {step}", 12, color=c.muted)
    for i, line in enumerate(lines):
        c.text(_MARGIN, 45 + i * 20, line, color=c.warning, bold=True)
    for x, w, label in (
        (_MARGIN, plan.width, "Stack memory"),
        (plan.left, plan.right - plan.left, "Heap memory"),
    ):
        c.rect(x, top, w, 24, c.band, radius=3)
        c.text(
            x + w // 2, top + 17, label, bold=True, center=True, color=c.heading
        )
    if not frames:
        c.text(_MARGIN, top + 53, "No recorded entries", color=c.muted)
    if not heap and not static:
        c.text(plan.left, top + 53, "No visible objects", color=c.muted)

    paths: dict[str, list[Arrow]] = defaultdict(list)
    crossings = set()
    cards = [
        (f, plan.frames[key])
        for key, f in zip(_calls(state), frames, strict=True)
    ]
    if static:
        cards.append((static, plan.static))
    cards.extend((card, plan.heap[key]) for key, card in heap.items())
    for card, slot in cards:
        origins = _paint(c, card, slot)
        turns: dict[int, int] = defaultdict(int)
        for x, y, key in origins:
            target = plan.heap[key]
            end = target.y + (42 if heap[key].detail else 24) + 10
            if key in plan.side:
                parent = plan.heap[plan.side[key]]
                lane = target.x - 16 - 8 * target.lane
                bends = f"H{lane} V{end}"
                if card.kind in ("frame", "static"):
                    approach = parent.y - 10 - 10 * target.lane
                    if card.kind == "frame":
                        crossings.add(approach)
                        entry = lanes[key]
                    else:
                        entry = plan.right + 10
                    bends = f"H{entry} V{approach} " + bends
            elif card.kind == "frame":
                bends = f"H{lanes[key]} V{end}"
                crossings.add(end)
            else:
                lane = outside[key]
                bends = ""
                if card.kind == "array":
                    bends = f"V{y + 23 + 10 * turns[y]} "
                    turns[y] += 1
                elif any(
                    parent in plan.heap and plan.heap[parent] is slot
                    for parent in plan.side.values()
                ):
                    lane = slot.x + slot.width + 10
                approach = target.y - 10
                bends += f"H{lane} V{approach} H{plan.left - 11} V{end}"
            paths[key].append(Arrow(x, y, bends, target.x, end, "left"))
    c.divider(plan.divider, top, plan.bottom, crossings, vertical=True)
    c.arrows(paths)
    return ElementTree.tostring(c.root, encoding="unicode")
