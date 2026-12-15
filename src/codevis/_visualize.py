"""Draw saved traces or pair one trusted execution with one drawing."""

import dataclasses
import pathlib
from collections.abc import Sequence
from typing import Literal, Protocol

import codevis_core as core
import codevis_renderer_memory_map as maps

from codevis import _jobs

_DEFAULT_OPTIONS = _jobs.TraceOptions()


class Renderer(Protocol):
    """A caller-owned renderer with a capability check before execution."""

    def supports(self, language: str) -> bool:
        """Checks a known language without drawing or launching a guest.

        Args:
            language: Language identifier such as java.

        Returns:
            Whether this renderer can draw the language.
        """
        ...

    def render(
        self,
        trace: core.Trace,
        *,
        step: int,
        theme: Literal["light", "dark"],
        layout: Literal["desktop", "compact"],
        width: int | None,
        allow_incomplete: bool,
    ) -> maps.RenderResult:
        """Draws one snapshot, marking incomplete images when permitted.

        Args:
            trace: Validated observations.
            step: One-based step number.
            theme: Color palette.
            layout: Arrangement of the stack and heap.
            width: Available desktop width in CSS pixels.
            allow_incomplete: Whether a marked image is permitted.

        Returns:
            An image, an explained skip or a failed drawing attempt.
        """
        ...


@dataclasses.dataclass(frozen=True)
class VisualizationResult:
    """Preserves both stages without copying the capture or image.

    Attributes:
        trace_result: Original execution result, absent on preflight refusal.
        render_result: Drawing outcome, absent when execution yielded no trace.
        trace: Captured observations, even after drawing fails.
        image: In-memory memory map on successful drawing.
        reason: Why a stage was skipped or failed, if applicable.
    """

    trace_result: _jobs.TraceResult | None
    render_result: maps.RenderResult | None

    @property
    def trace(self) -> core.Trace | None:
        """The original capture, if any."""
        return self.trace_result.trace if self.trace_result else None

    @property
    def image(self) -> maps.MemoryMap | None:
        """The original diagram, if any."""
        return self.render_result.image if self.render_result else None

    @property
    def reason(self) -> str | None:
        """A drawing issue or the execution failure that prevented drawing."""
        if self.render_result is None:
            if self.trace_result and self.trace_result.failure:
                return self.trace_result.failure
            return "No trace available to draw"
        return self.render_result.reason


def render(
    trace: core.Trace | _jobs.PathInput,
    *,
    step: int = 1,
    theme: Literal["light", "dark"] = "light",
    layout: Literal["desktop", "compact"] = "desktop",
    width: int | None = None,
    allow_incomplete: bool = False,
    renderer: Renderer = maps,
) -> maps.RenderResult:
    """Draws recorded observations without configuring Java or running a guest.

    Args:
        trace: A trace or path to a native or modern Java recording.
        step: One-based snapshot number. Defaults to the first.
        theme: Light or dark palette.
        layout: Desktop or compact arrangement.
        width: Available desktop width in CSS pixels.
        allow_incomplete: Permit a marked image of an interrupted run.
        renderer: Caller-owned renderer. Defaults to the memory map renderer.

    Returns:
        The diagram or a reason for skipping or failing to draw.

    Raises:
        OSError: Reading the saved trace failed.
        TypeError: A display option has the wrong type.
        ValueError: The input trace or display options are invalid.
        IndexError: The step is outside a nonempty recording.
    """
    maps.validate_options(step, theme, layout, width, allow_incomplete)
    if not isinstance(trace, core.Trace):
        trace = core.load(pathlib.Path(trace))
    decision = trace.render_decision(
        supported=renderer.supports(trace.language),
        allow_incomplete=allow_incomplete,
    )
    if decision == core.RenderDecision.NO_STEPS:
        return maps.RenderResult(
            "skipped", decision, reason="No recorded steps"
        )
    if decision == core.RenderDecision.UNSUPPORTED:
        return _unsupported(trace.language)
    if decision == core.RenderDecision.NEEDS_PERMISSION:
        return maps.RenderResult(
            "skipped", decision, reason="Incomplete run needs permission"
        )
    trace.snapshot(step)
    try:
        return renderer.render(
            trace,
            step=step,
            theme=theme,
            layout=layout,
            width=width,
            allow_incomplete=allow_incomplete,
        )
    except OSError as exc:
        return maps.RenderResult("failed", decision, reason=str(exc))


def _unsupported(language: str) -> maps.RenderResult:
    """Explains a missing capability before or after tracing.

    Args:
        language: Requested language.

    Returns:
        A refusal with the missing capability.
    """
    return maps.RenderResult(
        "skipped",
        core.RenderDecision.UNSUPPORTED,
        reason=f"Renderer does not support {language} snapshots",
    )


def visualize(
    source: str | _jobs.Job,
    *,
    stdin: str | None = None,
    args: Sequence[str] | None = None,
    options: _jobs.TraceOptions | None = None,
    tracer: _jobs.Tracer | None = None,
    cache: _jobs.CacheMode = "off",
    cache_dir: _jobs.PathInput | None = None,
    renderer: Renderer = maps,
    step: int = 1,
    theme: Literal["light", "dark"] = "light",
    layout: Literal["desktop", "compact"] = "desktop",
    width: int | None = None,
    allow_incomplete: bool = False,
) -> VisualizationResult:
    """Runs trusted Java at most once and retains the trace for redrawing.

    Args:
        source: Literal Java text or one job with its own inputs.
        stdin: Guest input for text only.
        args: Guest arguments for text only.
        options: Source roots and execution limits for text only.
        tracer: Caller-owned job callable or the preview adapter.
        cache: Execute fresh by default, reuse a match or refresh it.
        cache_dir: Private storage location required for reuse and refresh.
        renderer: Caller-owned renderer or the bundled memory map renderer.
        step: One-based snapshot number. Defaults to the first.
        theme: Light or dark palette.
        layout: Desktop or compact arrangement.
        width: Available desktop width in CSS pixels.
        allow_incomplete: Permit a marked image of an interrupted run.

    Returns:
        Both stages, including any capture after a skip or drawing failure.
        Only explicit caching can save a trace. Images stay in memory.

    Raises:
        TypeError: Invalid inputs or separate settings supplied with a job.
        ValueError: Invalid configuration, source selection or display setting.
        OSError: A source or executable is unavailable.
        IndexError: Step is not a positive integer.
        KeyboardInterrupt: Interrupted during tracing or drawing.
    """
    job = _jobs._as_job(source, stdin, args, options)
    maps.validate_options(step, theme, layout, width, allow_incomplete)
    if not renderer.supports("java"):
        return VisualizationResult(None, _unsupported("java"))
    result = _jobs.trace(job, tracer=tracer, cache=cache, cache_dir=cache_dir)
    if result.trace is None:
        return VisualizationResult(result, None)
    if result.trace.steps and step > len(result.trace.steps):
        drawing = maps.RenderResult(
            "skipped",
            result.trace.render_decision(
                supported=renderer.supports(result.trace.language),
                allow_incomplete=allow_incomplete,
            ),
            reason="Step outside the trace",
        )
    else:
        drawing = render(
            result.trace,
            renderer=renderer,
            step=step,
            theme=theme,
            layout=layout,
            width=width,
            allow_incomplete=allow_incomplete,
        )
    return VisualizationResult(result, drawing)


def visualize_file(
    path: _jobs.PathInput,
    *,
    stdin: str = "",
    args: Sequence[str] = (),
    options: _jobs.TraceOptions = _DEFAULT_OPTIONS,
    tracer: _jobs.Tracer | None = None,
    cache: _jobs.CacheMode = "off",
    cache_dir: _jobs.PathInput | None = None,
    renderer: Renderer = maps,
    step: int = 1,
    theme: Literal["light", "dark"] = "light",
    layout: Literal["desktop", "compact"] = "desktop",
    width: int | None = None,
    allow_incomplete: bool = False,
) -> VisualizationResult:
    """Visualizes one trusted Java file with explicit neighboring roots.

    Args:
        path: Java file for tracing after preflight.
        stdin: Guest input.
        args: Guest arguments.
        options: Source roots and execution limits.
        tracer: Caller-owned job callable or the preview adapter.
        cache: Execute fresh by default, reuse a match or refresh it.
        cache_dir: Private storage location required for reuse and refresh.
        renderer: Caller-owned renderer or the bundled memory map renderer.
        step: One-based snapshot number. Defaults to the first.
        theme: Light or dark palette.
        layout: Desktop or compact arrangement.
        width: Available desktop width in CSS pixels.
        allow_incomplete: Permit a marked image of an interrupted run.

    Returns:
        The original trace and drawing outcomes without automatic export.

    Raises:
        TypeError: An argument has the wrong type.
        ValueError: A source, display or execution setting is invalid.
        OSError: An input or executable is unavailable.
        IndexError: Step is not a positive integer.
        KeyboardInterrupt: Interrupted during tracing or drawing.
    """
    return visualize(
        _jobs.Job.from_file(path, stdin=stdin, args=args, options=options),
        tracer=tracer,
        cache=cache,
        cache_dir=cache_dir,
        renderer=renderer,
        step=step,
        theme=theme,
        layout=layout,
        width=width,
        allow_incomplete=allow_incomplete,
    )
