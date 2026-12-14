"""Swappable connector routing algorithms for ``cs1302-pycodevis``."""

from pycodevis.routing._base import (
    ArrowHead,
    CubicSegment,
    RoutedDiagram,
    RoutedEdge,
    RoutingAlgorithm,
    SharedTrunk,
    compute_union_bounds,
    get_router,
    list_routers,
    register_router,
    routing_registry,
)
from pycodevis.routing._curved import CURVED_ROUTER, CurvedRouter
from pycodevis.routing._orthogonal import ORTHOGONAL_ROUTER, OrthogonalRouter

__all__ = [
    "CURVED_ROUTER",
    "ORTHOGONAL_ROUTER",
    "ArrowHead",
    "CubicSegment",
    "CurvedRouter",
    "OrthogonalRouter",
    "RoutedDiagram",
    "RoutedEdge",
    "RoutingAlgorithm",
    "SharedTrunk",
    "compute_union_bounds",
    "get_router",
    "list_routers",
    "register_router",
    "routing_registry",
]
