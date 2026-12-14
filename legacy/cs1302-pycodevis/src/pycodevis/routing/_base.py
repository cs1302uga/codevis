"""Routing seam protocol, routed-diagram IR, union bounds, and registry."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pycodevis import layout, measure, registry


@dataclass(frozen=True)
class ArrowHead:
    """Triangular arrowhead geometry terminating a routed connector.

    Attributes:
        tip: Arrowhead point resting on the target box boundary.
        base_left: Left rear corner of the arrowhead triangle.
        base_right: Right rear corner of the arrowhead triangle.
    """

    tip: measure.Point
    base_left: measure.Point
    base_right: measure.Point

    def polygon_points(self) -> str:
        """Format triangle vertices for an SVG ``<polygon points=...>`` attr.

        Returns:
            Space-separated ``"x,y"`` coordinate triples formatted to 2 decimals.
        """
        return (
            f"{self.tip.x:.2f},{self.tip.y:.2f} "
            f"{self.base_left.x:.2f},{self.base_left.y:.2f} "
            f"{self.base_right.x:.2f},{self.base_right.y:.2f}"
        )

    def bounds(self) -> measure.Rect:
        """Return the axis-aligned bounding box of the arrowhead triangle.

        Returns:
            Tight ``Rect`` enclosing all three triangle vertices.
        """
        xs = (self.tip.x, self.base_left.x, self.base_right.x)
        ys = (self.tip.y, self.base_left.y, self.base_right.y)
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        return measure.Rect(min_x, min_y, max_x - min_x, max_y - min_y)


@dataclass(frozen=True)
class CubicSegment:
    """Single cubic Bezier curve segment ``B(t)`` for ``t in [0, 1]``.

    Attributes:
        p0: Start point.
        p1: First control point.
        p2: Second control point.
        p3: End point.
    """

    p0: measure.Point
    p1: measure.Point
    p2: measure.Point
    p3: measure.Point


@dataclass(frozen=True)
class SharedTrunk:
    """Shared terminal stem or upstream sweep corridor for joined connectors.

    Attributes:
        id: Deterministic trunk identifier.
        target_id: Target heap box identifier.
        edge_ids: Ordered ``PortSpec.id`` tuple of member edges (length >= 2).
        is_active: Homogeneous activity state shared by every member edge.
        join_point: Coordinate where member branches converge onto this trunk.
        path_d: SVG ``<path d=...>`` string for the shared spine/stem/corridor.
        arrowhead: Single deduplicated ``ArrowHead`` on ``target.body_bounds``
            for terminal trunks, or ``None`` for an upstream shared corridor
            feeding a terminal trunk.
        polyline: Underlying polyline vertices of the shared geometry.
        curves: Underlying ``CubicSegment`` tuples (non-empty for curved
            shared corridors).
        bounds: Exact bounding box enclosing the shared path and optional
            arrowhead.
    """

    id: str
    target_id: str
    edge_ids: tuple[str, ...]
    is_active: bool
    join_point: measure.Point
    path_d: str
    arrowhead: ArrowHead | None
    polyline: tuple[measure.Point, ...]
    curves: tuple[CubicSegment, ...]
    bounds: measure.Rect


@dataclass(frozen=True)
class RoutedEdge:
    """Fully routed connector geometry ready for SVG serialization.

    Attributes:
        port_id: Originating ``PortSpec.id``.
        owner_id: Originating box identifier.
        target_id: Target heap box identifier.
        is_active: ``True`` for highlighted stack or heap-to-heap edges.
        path_d: SVG ``<path d=...>`` string for the connector shaft (or unique
            branch when joined to a ``SharedTrunk``).
        dot: Center coordinate of the departure dot inside the source box.
        arrowhead: Terminal ``ArrowHead`` on the target box boundary (for
            joined edges, mirrors the shared trunk's ``ArrowHead``).
        polyline: Underlying polyline vertices (for orthogonal edges or
            linearized approximations).
        curves: Underlying ``CubicSegment`` tuples (non-empty for curved
            edges).
        bounds: Exact bounding box enclosing shaft, dot, and arrowhead.
        trunk_id: Optional ``SharedTrunk.id`` when this edge joins a shared
            trunk (``None`` for unjoined edges).
    """

    port_id: str
    owner_id: str
    target_id: str
    is_active: bool
    path_d: str
    dot: measure.Point
    arrowhead: ArrowHead
    polyline: tuple[measure.Point, ...]
    curves: tuple[CubicSegment, ...]
    bounds: measure.Rect
    trunk_id: str | None = None


@dataclass(frozen=True)
class RoutedDiagram:
    """Laid-out diagram paired with routed connector and shared-trunk geometry.

    Attributes:
        laid_out: Underlying ``LaidOutDiagram``.
        edges: Ordered routed connectors (empty when ``text_memory_labels`` is
            enabled or no heap references exist).
        trunks: Shared trunks and upstream shared corridors for joined edges.
    """

    laid_out: layout.LaidOutDiagram
    edges: tuple[RoutedEdge, ...]
    trunks: tuple[SharedTrunk, ...] = ()


class RoutingAlgorithm(Protocol):
    """Swappable connector routing seam.

    Attributes:
        name: Unique routing identifier.
    """

    @property
    def name(self) -> str:
        """Unique routing identifier."""
        ...

    def route(self, diagram: layout.LaidOutDiagram) -> RoutedDiagram:
        """Route all global connectors in ``diagram``.

        Args:
            diagram: Positioned ``LaidOutDiagram``.

        Returns:
            ``RoutedDiagram`` containing all routed edges.
        """
        ...


def compute_union_bounds(
    diagrams: Sequence[RoutedDiagram],
    *,
    padding: float = 4.0,
) -> measure.Rect:
    """Compute a tight union canvas rect enclosing boxes, shafts, and arrows.

    Intended to be called after routing across all steps of a multi-step
    sequence (or on a single diagram) so exterior routing lanes and cubic
    Bezier extrema are never clipped by the SVG ``viewBox``.

    Args:
        diagrams: One or more routed diagrams.
        padding: Uniform outer canvas margin in SVG user units.

    Returns:
        Axis-aligned ``Rect`` covering every box and routed edge plus
        ``padding``. Returns a minimal non-empty ``Rect`` if all diagrams are
        empty.
    """
    rects: list[measure.Rect] = []
    for diag in diagrams:
        for pb in diag.laid_out.all_boxes():
            rects.append(pb.bounds)
        for edge in diag.edges:
            rects.append(edge.bounds)
        for trunk in diag.trunks:
            rects.append(trunk.bounds)

    if not rects:
        return measure.Rect(
            0.0, 0.0, max(1.0, 2.0 * padding), max(1.0, 2.0 * padding)
        )

    min_x = min(r.left for r in rects) - padding
    min_y = min(r.top for r in rects) - padding
    max_x = max(r.right for r in rects) + padding
    max_y = max(r.bottom for r in rects) + padding
    return measure.Rect(
        x=min_x,
        y=min_y,
        width=max(1.0, max_x - min_x),
        height=max(1.0, max_y - min_y),
    )


routing_registry: registry.Registry[RoutingAlgorithm] = registry.Registry(
    "routing"
)


def register_router(
    adapter: RoutingAlgorithm,
    *,
    replace: bool = False,
) -> None:
    """Register a custom routing adapter in ``routing_registry``.

    Args:
        adapter: Adapter satisfying ``RoutingAlgorithm``.
        replace: When ``True``, overwrite an existing registration.
    """
    routing_registry.register(adapter, replace=replace)


def get_router(name: str) -> RoutingAlgorithm:
    """Look up a registered routing adapter by name.

    Args:
        name: Routing adapter identifier.

    Returns:
        Registered ``RoutingAlgorithm``.
    """
    return routing_registry.get(name)


def list_routers() -> tuple[str, ...]:
    """Return sorted names of registered routing adapters.

    Returns:
        Sorted tuple of routing adapter names.
    """
    return routing_registry.names()
