"""Public package facade for ``cs1302-pycodevis`` (``pycodevis``).

Exposes the core error hierarchy, registries, and high-level rendering and
tracing entry points as implementation slices land.
"""

from pycodevis.errors import (
    FontMetricsError,
    LayoutError,
    ProvisioningError,
    PyCodeVisError,
    RegistryError,
    RoutingError,
    TraceError,
    TraceParseError,
)
from pycodevis.registry import NamedAdapter, Registry

__version__ = "0.1.0"

__all__ = [
    "FontMetricsError",
    "LayoutError",
    "NamedAdapter",
    "ProvisioningError",
    "PyCodeVisError",
    "Registry",
    "RegistryError",
    "RoutingError",
    "TraceError",
    "TraceParseError",
    "__version__",
]
