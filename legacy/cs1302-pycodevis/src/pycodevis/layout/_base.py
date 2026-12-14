"""Layout seam protocol, placed-diagram IR, and layout adapter registry."""

from dataclasses import dataclass
from typing import Protocol

from pycodevis import measure, registry

STACK_LEFT_X = 16.0
STACK_TOP_Y = 16.0
STACK_GAP_Y = 16.0
HEAP_COLUMN_GAP_X = 56.0
HEAP_ITEM_GAP_X = 48.0
HEAP_ROW_GAP_Y = 18.0


@dataclass(frozen=True)
class PlacedBox:
    """A ``MeasuredBox`` placed at absolute SVG coordinates ``(x, y)``.

    Attributes:
        box: Underlying measured box geometry.
        x: Absolute left coordinate.
        y: Absolute top coordinate.
    """

    box: measure.MeasuredBox
    x: float
    y: float

    @property
    def bounds(self) -> measure.Rect:
        """Absolute outer bounding rectangle."""
        return measure.Rect(self.x, self.y, self.box.width, self.box.height)

    @property
    def body_bounds(self) -> measure.Rect:
        """Absolute attachable inner body rectangle."""
        return self.box.body_rect.translate(self.x, self.y)


@dataclass(frozen=True)
class LaidOutDiagram:
    """Diagram with absolute coordinates for every stack and heap box.

    Attributes:
        measured: Source ``MeasuredDiagram``.
        stack_boxes: Placed statics and stack frames.
        heap_boxes: Placed heap objects.
        heap_rows: Ordered row membership of heap IDs (used for multi-step
            mental-map warm-start).
    """

    measured: measure.MeasuredDiagram
    stack_boxes: tuple[PlacedBox, ...]
    heap_boxes: tuple[PlacedBox, ...]
    heap_rows: tuple[tuple[str, ...], ...] = ()

    def all_boxes(self) -> tuple[PlacedBox, ...]:
        """Return all placed stack and heap boxes.

        Returns:
            Concatenated tuple of placed stack and heap boxes.
        """
        return self.stack_boxes + self.heap_boxes

    def box_map(self) -> dict[str, PlacedBox]:
        """Return a mapping from box ID to ``PlacedBox``.

        Returns:
            Dictionary keyed by ``PlacedBox.box.id``.
        """
        return {pb.box.id: pb for pb in self.all_boxes()}


class LayoutAlgorithm(Protocol):
    """Swappable layout seam placing measured boxes in 2D diagram space.

    Attributes:
        name: Unique layout identifier.
    """

    @property
    def name(self) -> str:
        """Unique layout identifier."""
        ...

    def layout(
        self,
        diagram: measure.MeasuredDiagram,
        *,
        previous: LaidOutDiagram | None = None,
    ) -> LaidOutDiagram:
        """Place all boxes in ``diagram`` without overlap.

        Args:
            diagram: Measured diagram geometry.
            previous: Optional previous step's layout for opt-in multi-step
                mental-map stability (``None`` for pure single-step layout).

        Returns:
            ``LaidOutDiagram`` with absolute box coordinates.
        """
        ...


def place_stack_column(
    stack_boxes: tuple[measure.MeasuredBox, ...],
) -> tuple[tuple[PlacedBox, ...], float]:
    """Place statics and stack frames vertically along the left column.

    Args:
        stack_boxes: Ordered stack-column boxes (statics above frames).

    Returns:
        Tuple ``(placed_boxes, heap_origin_x)``.
    """
    placed: list[PlacedBox] = []
    cur_y = STACK_TOP_Y
    max_right = STACK_LEFT_X
    for box in stack_boxes:
        pb = PlacedBox(box=box, x=STACK_LEFT_X, y=cur_y)
        placed.append(pb)
        cur_y = pb.bounds.bottom + STACK_GAP_Y
        max_right = max(max_right, pb.bounds.right)
    heap_origin_x = max_right + HEAP_COLUMN_GAP_X if placed else STACK_LEFT_X
    return (tuple(placed), heap_origin_x)


layout_registry: registry.Registry[LayoutAlgorithm] = registry.Registry(
    "layout"
)


def register_layout(
    adapter: LayoutAlgorithm,
    *,
    replace: bool = False,
) -> None:
    """Register a custom layout adapter in ``layout_registry``.

    Args:
        adapter: Adapter satisfying ``LayoutAlgorithm``.
        replace: When ``True``, overwrite an existing registration.
    """
    layout_registry.register(adapter, replace=replace)


def get_layout(name: str) -> LayoutAlgorithm:
    """Look up a registered layout adapter by name.

    Args:
        name: Layout adapter identifier.

    Returns:
        Registered ``LayoutAlgorithm``.
    """
    return layout_registry.get(name)


def list_layouts() -> tuple[str, ...]:
    """Return sorted names of registered layout adapters.

    Returns:
        Sorted tuple of layout names.
    """
    return layout_registry.names()
