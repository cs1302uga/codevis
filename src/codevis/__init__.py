"""List bundled choices, discover breakpoints or trace trusted Java programs."""

from codevis._jobs import (
    Breakpoint,
    BreakpointResult,
    Job,
    TraceOptions,
    TraceResult,
    breakpoints,
    breakpoints_file,
    trace,
    trace_file,
)

__all__ = [
    "Breakpoint",
    "BreakpointResult",
    "Job",
    "TraceOptions",
    "TraceResult",
    "breakpoints",
    "breakpoints_file",
    "renderers",
    "trace",
    "trace_file",
    "tracers",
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
