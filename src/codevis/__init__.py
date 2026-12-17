"""Trace and visualize trusted Java or redraw a saved trace without Java."""

from codevis_renderer_memory_map import RenderResult

from codevis._cache import (
    CacheEntry,
    clear_cache,
    inspect_cache,
    remove_cache_entry,
)
from codevis._java_export import JavaTraceReceipt, export_java, save_java_trace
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
    cancellation_requested,
    trace,
    trace_file,
)
from codevis._session import Session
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
    "CacheEntry",
    "CacheIdentity",
    "CacheMode",
    "JavaTraceReceipt",
    "Job",
    "RenderResult",
    "Renderer",
    "Session",
    "TraceOptions",
    "TraceResult",
    "VisualizationResult",
    "breakpoints",
    "breakpoints_file",
    "cancellation_requested",
    "clear_cache",
    "export_java",
    "inspect_cache",
    "remove_cache_entry",
    "render",
    "renderers",
    "save_java_trace",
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
