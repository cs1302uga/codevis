"""High-level staged orchestration from Java or modern traces to SVGs.

Coordinates tracing, model preparation, cross-step box measurement, swappable
layout, swappable routing, shared post-routing canvas bounds, and accessible
SVG rendering while exposing ``RoutedScene`` for cheap theme/color-mode swaps.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from pycodevis import (
    errors,
    fonts,
    measure,
    model,
    registry,
    routing,
    svg,
    themes,
    tracing,
)
from pycodevis import (
    layout as layout_mod,
)


@dataclass(frozen=True)
class TraceOptions:
    """Configuration forwarded to ``pycodevis.tracing.trace_java_raw``.

    Attributes:
        toolchain: Optional pre-provisioned ``Toolchain``.
        cache: Optional ``TraceCache`` instance.
        class_path: Optional extra classpath entries.
        stdin: Optional inline guest stdin string.
        stdin_file: Optional file path supplying guest stdin.
        type_style: Type name style (``"simple"`` or ``"fqn"``).
        remove_main_args: Omit ``args`` parameter from ``main``.
        remove_method_this: Omit ``this`` receiver metadata.
        eval_enum_hash: Eagerly evaluate lazy enum hash codes.
        max_snapshots: Snapshot budget forwarded to ``--max-snapshots``.
        inspection: Tracer inspection policy (``"TRUSTED"`` or ``"FIELDS"``).
        timeout_secs: Timeout in seconds (finite ``> 0``) or ``None``.
    """

    toolchain: tracing.Toolchain | None = None
    cache: tracing.TraceCache | None = None
    class_path: tuple[Path | str, ...] = ()
    stdin: str | None = None
    stdin_file: Path | None = None
    type_style: Literal["simple", "fqn"] = "simple"
    remove_main_args: bool = True
    remove_method_this: bool = False
    eval_enum_hash: bool = True
    max_snapshots: int = 1000
    inspection: Literal["TRUSTED", "FIELDS"] = "TRUSTED"
    timeout_secs: float | None = 30.0


@dataclass(frozen=True)
class RenderConfig:
    """Composed immutable configuration for the visualization pipeline.

    Attributes:
        model_options: Semantic trace preparation options.
        measure_options: Box measurement options.
        svg_options: Accessible SVG serialization options.
        layout: Layout adapter name or concrete ``LayoutAlgorithm`` instance.
        router: Routing adapter name or concrete ``RoutingAlgorithm`` instance.
        theme: Theme adapter name or concrete ``Theme`` instance.
        font_engine: Optional explicit ``FontMetricsEngine`` (defaults to the
            bundled Recursive engine).
        layout_registry: Optional local layout registry overriding defaults.
        routing_registry: Optional local routing registry overriding defaults.
        theme_registry: Optional local theme registry overriding defaults.
    """

    model_options: model.ModelOptions = field(
        default_factory=model.ModelOptions
    )
    measure_options: measure.MeasureOptions = field(
        default_factory=measure.MeasureOptions
    )
    svg_options: svg.SvgOptions = field(default_factory=svg.SvgOptions)
    layout: str | layout_mod.LayoutAlgorithm = "row-packing"
    router: str | routing.RoutingAlgorithm = "orthogonal"
    theme: str | themes.Theme = "default"
    font_engine: fonts.FontMetricsEngine | None = None
    layout_registry: registry.Registry[layout_mod.LayoutAlgorithm] | None = None
    routing_registry: registry.Registry[routing.RoutingAlgorithm] | None = None
    theme_registry: registry.Registry[themes.Theme] | None = None


@dataclass(frozen=True)
class RoutedScene:
    """Cached laid-out and routed multi-step scene decoupled from paint colors.

    Re-rendering any step in ``RoutedScene`` with a different palette or
    ``ColorMode`` (sharing the same ``TypographySpec``) reuses all geometry
    without re-running measurement, layout, or connector routing.

    Attributes:
        diagrams: Ordered routed diagrams for each selected step.
        canvas_bounds: Post-routing shared union canvas rectangle.
        typography: Canonical ``TypographySpec`` used during measurement.
    """

    diagrams: tuple[routing.RoutedDiagram, ...]
    canvas_bounds: measure.Rect
    typography: themes.TypographySpec


def _resolve_layout(
    spec: str | layout_mod.LayoutAlgorithm,
    reg: registry.Registry[layout_mod.LayoutAlgorithm] | None,
) -> layout_mod.LayoutAlgorithm:
    """Resolve a layout adapter name or direct instance.

    Args:
        spec: Registered name or concrete adapter.
        reg: Optional local registry override.

    Returns:
        Resolved ``LayoutAlgorithm``.
    """
    if isinstance(spec, str):
        active = reg if reg is not None else layout_mod.layout_registry
        return active.get(spec)
    return spec


def _resolve_router(
    spec: str | routing.RoutingAlgorithm,
    reg: registry.Registry[routing.RoutingAlgorithm] | None,
) -> routing.RoutingAlgorithm:
    """Resolve a routing adapter name or direct instance.

    Args:
        spec: Registered name or concrete adapter.
        reg: Optional local registry override.

    Returns:
        Resolved ``RoutingAlgorithm``.
    """
    if isinstance(spec, str):
        active = reg if reg is not None else routing.routing_registry
        return active.get(spec)
    return spec


def _resolve_theme(
    spec: str | themes.Theme,
    reg: registry.Registry[themes.Theme] | None,
) -> themes.Theme:
    """Resolve a theme adapter name or direct instance.

    Args:
        spec: Registered name or concrete theme.
        reg: Optional local registry override.

    Returns:
        Resolved ``Theme``.
    """
    if isinstance(spec, str):
        active = reg if reg is not None else themes.theme_registry
        return active.get(spec)
    return spec


def build_routed_scene(
    steps: Sequence[model.Step],
    config: RenderConfig | None = None,
) -> RoutedScene:
    """Prepare, measure, lay out, and route one or more trace steps.

    Args:
        steps: Non-empty sequence of parsed ``Step`` snapshots.
        config: Optional ``RenderConfig`` specifying adapters and options.

    Returns:
        ``RoutedScene`` with shared column budgets and post-routing union
        canvas bounds.

    Raises:
        ValidationError: If ``steps`` is empty.
    """
    if not steps:
        raise errors.ValidationError(
            "Cannot build a routed scene from zero steps."
        )
    cfg = config if config is not None else RenderConfig()
    theme_obj = _resolve_theme(cfg.theme, cfg.theme_registry)
    layout_obj = _resolve_layout(cfg.layout, cfg.layout_registry)
    router_obj = _resolve_router(cfg.router, cfg.routing_registry)
    engine = (
        cfg.font_engine
        if cfg.font_engine is not None
        else fonts.default_font_engine()
    )

    prepared = tuple(
        model.prepare_step(step, cfg.model_options) for step in steps
    )
    measured = measure.measure_steps(
        prepared,
        cfg.measure_options,
        theme_obj.typography,
        engine,
    )

    routed: list[routing.RoutedDiagram] = []
    prev_layout: layout_mod.LaidOutDiagram | None = None
    for diag in measured:
        laid = layout_obj.layout(diag, previous=prev_layout)
        routed.append(router_obj.route(laid))
        prev_layout = laid

    union = routing.compute_union_bounds(routed, padding=4.0)
    return RoutedScene(
        diagrams=tuple(routed),
        canvas_bounds=union,
        typography=theme_obj.typography,
    )


def render_scene_step(
    scene: RoutedScene,
    step_index: int = -1,
    *,
    theme: str | themes.Theme = "default",
    options: svg.SvgOptions | None = None,
    theme_registry: registry.Registry[themes.Theme] | None = None,
    step_id_suffix: bool = False,
) -> str:
    """Render a single step from a cached ``RoutedScene`` as accessible SVG.

    Args:
        scene: Pre-built ``RoutedScene``.
        step_index: Zero-based or negative index into ``scene.diagrams``.
        theme: Theme adapter name or instance sharing ``scene.typography``.
        options: Optional ``SvgOptions``.
        theme_registry: Optional local theme registry override.
        step_id_suffix: When ``True``, append ``step-{idx}-`` to ``id_prefix``
            so multiple steps embedded in one document have unique ARIA IDs.

    Returns:
        Accessible SVG document string.

    Raises:
        ValidationError: If ``step_index`` is out of range or ``theme``'s
            typography differs from ``scene.typography``.
    """
    total = len(scene.diagrams)
    idx = step_index + total if step_index < 0 else step_index
    if idx < 0 or idx >= total:
        raise errors.ValidationError(
            f"step_index {step_index} out of range for {total} step(s)."
        )
    theme_obj = _resolve_theme(theme, theme_registry)
    opts = options if options is not None else svg.SvgOptions()
    if step_id_suffix:
        opts = replace(opts, id_prefix=f"{opts.id_prefix}step-{idx}-")
    return svg.render_svg(
        scene.diagrams[idx],
        theme=theme_obj,
        options=opts,
        canvas_bounds=scene.canvas_bounds,
    )


def render_trace_steps(
    trace: model.Trace,
    *,
    breakpoints: Sequence[int] | None = None,
    all_steps: bool = False,
    config: RenderConfig | None = None,
) -> tuple[str, ...]:
    """Select and render one or more steps from a parsed ``Trace`` to SVG.

    When multiple steps are selected, each SVG receives a distinct step-scoped
    ARIA ID suffix (``step-0-``, ``step-1-``, ...) and shares unified stack
    column widths and post-routing union canvas bounds.

    Args:
        trace: Parsed modern ``Trace``.
        breakpoints: Optional 1-based line numbers to select.
        all_steps: Select every step in chronological order.
        config: Optional ``RenderConfig``.

    Returns:
        Tuple of accessible SVG strings matching selected steps in order.
    """
    cfg = config if config is not None else RenderConfig()
    selected = model.select_steps(
        trace,
        breakpoints=breakpoints,
        all_steps=all_steps,
    )
    scene = build_routed_scene(selected, cfg)
    multi = len(scene.diagrams) > 1
    return tuple(
        render_scene_step(
            scene,
            idx,
            theme=cfg.theme,
            options=cfg.svg_options,
            theme_registry=cfg.theme_registry,
            step_id_suffix=multi,
        )
        for idx in range(len(scene.diagrams))
    )


def render_trace(
    trace: model.Trace,
    *,
    step_index: int = -1,
    config: RenderConfig | None = None,
) -> str:
    """Render a single step from a parsed ``Trace`` as an accessible SVG.

    Args:
        trace: Parsed modern ``Trace``.
        step_index: Zero-based or negative step index (default ``-1``, final
            step).
        config: Optional ``RenderConfig``.

    Returns:
        Accessible SVG document string.

    Raises:
        ValidationError: If ``trace`` has no steps or ``step_index`` is invalid.
    """
    if not trace.steps:
        raise errors.ValidationError("Trace contains no renderable steps.")
    total = len(trace.steps)
    idx = step_index + total if step_index < 0 else step_index
    if idx < 0 or idx >= total:
        raise errors.ValidationError(
            f"step_index {step_index} out of range for {total} step(s)."
        )
    cfg = config if config is not None else RenderConfig()
    scene = build_routed_scene((trace.steps[idx],), cfg)
    return render_scene_step(
        scene,
        0,
        theme=cfg.theme,
        options=cfg.svg_options,
        theme_registry=cfg.theme_registry,
    )


def _read_java_source(source: str | Path) -> str:
    """Return Java source text from either a ``Path`` or inline source string.

    Args:
        source: ``Path`` to a ``.java`` file or raw Java source string.

    Returns:
        UTF-8 Java source text.
    """
    if isinstance(source, Path):
        return source.read_text(encoding="utf-8")
    return source


def trace_java(
    source: str | Path,
    *,
    breakpoints: Sequence[int] | None = None,
    all_breakpoints: bool = False,
    accumulate_breakpoints: bool = False,
    options: TraceOptions | None = None,
) -> model.Trace:
    """Compile, trace, and parse Java source into an immutable ``Trace``.

    Args:
        source: Path to a ``.java`` file or inline Java source string.
        breakpoints: Optional 1-based breakpoint line numbers.
        all_breakpoints: Capture every reachable executable breakpoint.
        accumulate_breakpoints: Accumulate repeated hits at breakpoint lines.
        options: Optional ``TraceOptions``.

    Returns:
        Parsed modern ``Trace`` object.
    """
    opts = options if options is not None else TraceOptions()
    raw = tracing.trace_java_raw(
        _read_java_source(source),
        toolchain=opts.toolchain,
        cache=opts.cache,
        breakpoints=breakpoints,
        all_breakpoints=all_breakpoints,
        accumulate_breakpoints=accumulate_breakpoints,
        class_path=opts.class_path,
        stdin=opts.stdin,
        stdin_file=opts.stdin_file,
        type_style=opts.type_style,
        remove_main_args=opts.remove_main_args,
        remove_method_this=opts.remove_method_this,
        eval_enum_hash=opts.eval_enum_hash,
        max_snapshots=opts.max_snapshots,
        inspection=opts.inspection,
        timeout_secs=opts.timeout_secs,
    )
    return model.parse_modern_trace(raw)


def render_java_steps(
    source: str | Path,
    *,
    breakpoints: Sequence[int] | None = None,
    all_breakpoints: bool = False,
    accumulate_breakpoints: bool = False,
    trace_options: TraceOptions | None = None,
    render_config: RenderConfig | None = None,
) -> tuple[str, ...]:
    """Trace Java source and render all captured steps as accessible SVGs.

    Args:
        source: Path to a ``.java`` file or inline Java source string.
        breakpoints: Optional 1-based breakpoint line numbers.
        all_breakpoints: Capture every reachable executable breakpoint.
        accumulate_breakpoints: Accumulate repeated hits at breakpoint lines.
        trace_options: Optional ``TraceOptions``.
        render_config: Optional ``RenderConfig``.

    Returns:
        Tuple of accessible SVG strings in chronological order.
    """
    trace = trace_java(
        source,
        breakpoints=breakpoints,
        all_breakpoints=all_breakpoints,
        accumulate_breakpoints=accumulate_breakpoints,
        options=trace_options,
    )
    multi = (
        all_breakpoints
        or accumulate_breakpoints
        or (breakpoints is not None and len(set(breakpoints)) > 1)
    )
    return render_trace_steps(
        trace,
        all_steps=multi,
        config=render_config,
    )


def render_java(
    source: str | Path,
    *,
    breakpoint: int | None = None,
    trace_options: TraceOptions | None = None,
    render_config: RenderConfig | None = None,
) -> str:
    """Trace Java source and render a single snapshot as an accessible SVG.

    Args:
        source: Path to a ``.java`` file or inline Java source string.
        breakpoint: Optional 1-based breakpoint line number; defaults to the
            final execution snapshot.
        trace_options: Optional ``TraceOptions``.
        render_config: Optional ``RenderConfig``.

    Returns:
        Accessible SVG document string.
    """
    bps = (breakpoint,) if breakpoint is not None else None
    trace = trace_java(
        source,
        breakpoints=bps,
        options=trace_options,
    )
    return render_trace(trace, step_index=-1, config=render_config)
