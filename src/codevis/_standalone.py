"""Run a fresh integrated job with the standalone Java tracer."""

from typing import cast

import codevis_tracer_java as tracer
from codevis_core import java

from codevis import _jobs


def trace(
    job: _jobs.Job, *, breakpoints: tuple[int | str, ...] | None = None
) -> _jobs.TraceResult:
    """Adapts one execution and retains its separate v1 job evidence.

    Args:
        job: Integrated source, input, arguments and finite limits.
        breakpoints: Selected locations, or None for chronological tracing.

    Returns:
        Native observations and the job facts needed for later delivery.

    Raises:
        ValueError: Unsupported preview settings or malformed observations.
        TypeError: Invalid source options or result fields.
        OSError: A source or the selected JDK is unavailable.
    """
    limits = vars(job.options).copy()
    if limits.pop("heap_mib") != _jobs.TraceOptions().heap_mib:
        raise ValueError("The shared preview heap setting is unsupported")
    options = tracer.TraceOptions(
        **limits,
        all_breakpoints=breakpoints is None,
        breakpoints=breakpoints or (),
        remove_main_args=True,
        type_style="simple",
    )
    request = tracer.Job(
        source=job.text,
        paths=job.files,
        main_class=job.main_class,
        stdin=job.stdin,
        args=tuple(job.args),
        options=options,
    )
    with tracer.Session() as session:
        result = session.trace(request)
    adapted = java.adapt(cast(java.Result, result))
    return _jobs.TraceResult(
        adapted.trace,
        adapted.diagnostics,
        result.reason,
        _java_facts=result._replace(capture=None),
    )
