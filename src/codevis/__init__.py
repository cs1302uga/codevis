"""Trace and visualize trusted Java or redraw a saved trace without Java."""

from codevis_renderer_memory_map import RenderResult

from codevis._jobs import (
    Breakpoint,
    BreakpointResult,
    CacheIdentity,
    CacheMode,
    Job,
    TraceOptions,
    TraceResult,
    breakpoints,
    breakpoints_file,
    trace,
    trace_file,
)
from codevis._visualize import (
    Renderer,
    VisualizationResult,
    render,
    visualize,
    visualize_file,
)

__all__ = [
    "Breakpoint",
    "BreakpointResult",
    "CacheIdentity",
    "CacheMode",
    "Job",
    "RenderResult",
    "Renderer",
    "TraceOptions",
    "TraceResult",
    "VisualizationResult",
    "breakpoints",
    "breakpoints_file",
    "render",
    "renderers",
    "trace",
    "trace_file",
    "tracers",
    "visualize",
    "visualize_file",
]


def tracers() -> tuple[str, ...]:
    """Lists bundled tracer choices without probing the local JDK.

    Returns:
        Tracer identifiers in display order.
    """
    return ("java",)


def renderers() -> tuple[str, ...]:
    """Lists bundled renderer choices without starting a renderer.

    Returns:
        Renderer identifiers in display order.
    """
    return ("memory-map",)
