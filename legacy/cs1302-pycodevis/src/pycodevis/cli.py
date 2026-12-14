"""Command-line interface for ``cs1302-pycodevis`` (``pycodevis``).

Exposes ``render``, ``trace``, ``breakpoints``, and ``list`` subcommands built
strictly on stdlib ``argparse``.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pycodevis import (
    errors,
    layout,
    measure,
    model,
    output,
    pipeline,
    routing,
    themes,
    tracing,
)


def _parse_array_orientation_override(
    raw: str,
) -> tuple[str, model.ArrayOrientation]:
    """Parse an ``ID=ORIENTATION`` CLI argument.

    Args:
        raw: CLI string in ``<heap_id>=horizontal|vertical`` form.

    Returns:
        Tuple ``(heap_id, orientation)``.

    Raises:
        argparse.ArgumentTypeError: If format or orientation is invalid.
    """
    if "=" not in raw:
        raise argparse.ArgumentTypeError(
            f"Expected ID=horizontal|vertical; got {raw!r}."
        )
    obj_id, orient = raw.split("=", 1)
    obj_id = obj_id.strip()
    orient = orient.strip()
    if not obj_id or orient not in {"horizontal", "vertical"}:
        raise argparse.ArgumentTypeError(
            f"Invalid array orientation override {raw!r}; expected "
            "ID=horizontal or ID=vertical."
        )
    return (obj_id, orient)


def _parse_cli_breakpoint(raw: str) -> str:
    """Validate and canonicalize a CLI ``-b/--breakpoint`` selector.

    Args:
        raw: CLI string such as ``"12"``, ``"Helper.java:5"``, or
            ``"pkg/Helper.java:5"``.

    Returns:
        Canonical breakpoint string.

    Raises:
        argparse.ArgumentTypeError: If ``raw`` is not a valid breakpoint spec.
    """
    try:
        return model.parse_breakpoint_spec(raw).format()
    except errors.ValidationError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_tracing_flags(parser: argparse.ArgumentParser) -> None:
    """Attach Java tracing options shared by ``render`` and ``trace``.

    Args:
        parser: Subcommand ``ArgumentParser`` to populate.
    """
    parser.add_argument(
        "-b",
        "--breakpoint",
        dest="breakpoints",
        action="append",
        type=_parse_cli_breakpoint,
        default=None,
        help=(
            "Breakpoint selector: 1-based line (e.g. 12), File.java:line, "
            "or pkg/File.java:line (repeatable)."
        ),
    )
    parser.add_argument(
        "-a",
        "--all-breakpoints",
        action="store_true",
        help="Capture every reachable executable breakpoint.",
    )
    parser.add_argument(
        "--accumulate-breakpoints",
        action="store_true",
        help="Accumulate repeated hits at breakpoint lines.",
    )
    parser.add_argument(
        "--class-path",
        dest="class_path",
        action="append",
        default=None,
        help="Additional classpath entry for Java compilation/tracing.",
    )
    stdin_group = parser.add_mutually_exclusive_group()
    stdin_group.add_argument(
        "--stdin",
        dest="guest_stdin",
        default=None,
        help="Inline standard input string for the traced Java program.",
    )
    stdin_group.add_argument(
        "--stdin-file",
        dest="stdin_file",
        type=Path,
        default=None,
        help="File providing standard input for the traced Java program.",
    )
    parser.add_argument(
        "--type-style",
        choices=("simple", "fqn"),
        default=None,
        help="Tracer type-name style (default: simple).",
    )
    main_args = parser.add_mutually_exclusive_group()
    main_args.add_argument(
        "--remove-main-args",
        dest="remove_main_args",
        action="store_true",
        default=None,
        help="Omit String[] args from main (default).",
    )
    main_args.add_argument(
        "--keep-main-args",
        dest="remove_main_args",
        action="store_false",
        help="Keep String[] args in main.",
    )
    parser.add_argument(
        "--remove-method-this",
        action="store_true",
        default=False,
        help="Omit synthetic 'this' receiver metadata from stack frames.",
    )
    parser.add_argument(
        "--no-eval-enum-hash",
        action="store_true",
        default=False,
        help="Do not eagerly evaluate lazy enum hash codes.",
    )
    parser.add_argument(
        "--max-snapshots",
        type=int,
        default=None,
        help="Snapshot budget passed to --max-snapshots (default: 1000).",
    )
    parser.add_argument(
        "--inspection",
        choices=("TRUSTED", "FIELDS"),
        default=None,
        help="Tracer inspection policy (default: TRUSTED).",
    )
    parser.add_argument(
        "--jdk",
        type=Path,
        default=None,
        help="Explicit JDK 21+ home directory.",
    )
    parser.add_argument(
        "--tracer-jar",
        type=Path,
        default=None,
        help="Explicit prebuilt code-tracer.jar path.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Execution timeout in seconds (default: 30).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Cache root directory for provisioned toolchain and trace cache.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        default=False,
        help="Bypass the disk trace cache.",
    )


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level ``pycodevis`` argument parser.

    Returns:
        Configured ``argparse.ArgumentParser``.
    """
    parser = argparse.ArgumentParser(
        prog="pycodevis",
        description=(
            "Generate accessible SVG, PNG, WebP, and JPEG memory maps "
            "from Java source files or modern cs1302-tracer JSON traces."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # render subcommand
    p_render = sub.add_parser(
        "render",
        help="Render a Java source file or modern trace JSON to SVG/PNG/WebP/JPEG.",
    )
    p_render.add_argument(
        "inputs",
        nargs="+",
        help=(
            "One or more .java files (provide all Java source files needed by "
            "the example), a single .json modern trace, or '-' for stdin."
        ),
    )
    p_render.add_argument(
        "--input-format",
        choices=("java", "json"),
        default=None,
        help="Explicit input format (required when input is '-').",
    )
    p_render.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help=(
            "Output file path (omit for stdout on single-step renders; "
            "multi-step renders write stem.0.<ext>, ..., stem.<ext>)."
        ),
    )
    p_render.add_argument(
        "--format",
        dest="output_format",
        default=None,
        help=(
            "Output format (svg, png, webp, jpeg/jpg; inferred from -o "
            "extension when omitted, else svg)."
        ),
    )
    _add_tracing_flags(p_render)
    p_render.add_argument(
        "--layout",
        default="row-packing",
        help="Registered layout algorithm name (default: row-packing).",
    )
    p_render.add_argument(
        "--router",
        default="orthogonal",
        help="Registered connector router name (default: orthogonal).",
    )
    p_render.add_argument(
        "--no-join-arrows",
        action="store_true",
        help=(
            "Disable same-side arrow joining for built-in orthogonal and "
            "curved routers."
        ),
    )
    p_render.add_argument(
        "--theme",
        default="default",
        help="Registered theme name (default: default).",
    )
    p_render.add_argument(
        "--color-mode",
        choices=themes.COLOR_MODES,
        default=None,
        help="Color mode (default: adaptive for svg, light for raster).",
    )
    p_render.add_argument(
        "--string-style",
        choices=("default", "compact", "inline"),
        default="default",
        help="String heap presentation style (default: default).",
    )
    p_render.add_argument(
        "--array-orientation",
        choices=("horizontal", "vertical"),
        default="horizontal",
        help="Base 1D array orientation (default: horizontal).",
    )
    p_render.add_argument(
        "--alternate-array-orientations",
        action="store_true",
        help="Flip orientation on even-dimensional arrays (2D, 4D, ...).",
    )
    p_render.add_argument(
        "--array-orientation-for",
        dest="array_orientations",
        action="append",
        type=_parse_array_orientation_override,
        default=[],
        help="Per-object array orientation override as ID=horizontal|vertical.",
    )
    p_render.add_argument(
        "--text-memory-labels",
        action="store_true",
        help="Display @id memory labels inside value boxes instead of arrows.",
    )
    p_render.add_argument(
        "--no-types",
        action="store_true",
        help="Hide declared type labels.",
    )
    p_render.add_argument(
        "--strip-type-prefix",
        dest="strip_type_prefixes",
        action="append",
        default=None,
        help="Type package prefix to strip (repeatable; default: java.lang.).",
    )
    p_render.add_argument(
        "--include-enum-static-fields",
        action="store_true",
        help="Show synthetic enum $VALUES and enum constant static fields.",
    )
    p_render.add_argument(
        "--include-unreachable-heap-objects",
        action="store_true",
        help=(
            "Keep heap objects not transitively reachable from retained "
            "stack frames or static fields."
        ),
    )
    p_render.add_argument(
        "--scale",
        type=float,
        default=None,
        help="Scale factor (default: 1.0 for svg, 2.0 for raster).",
    )
    p_render.add_argument(
        "--background",
        choices=("opaque", "transparent"),
        default=None,
        help="Raster background mode: opaque (default) or transparent (PNG/WebP).",
    )
    p_render.add_argument(
        "--quality",
        type=int,
        default=None,
        help="Compression quality 1..100 for JPEG or lossy WebP.",
    )
    webp_mode = p_render.add_mutually_exclusive_group()
    webp_mode.add_argument(
        "--lossless",
        dest="lossless",
        action="store_true",
        default=None,
        help="Encode lossless WebP (default for WebP).",
    )
    webp_mode.add_argument(
        "--lossy",
        dest="lossless",
        action="store_false",
        help="Encode lossy WebP (enables --quality).",
    )
    p_render.add_argument(
        "--max-pixels",
        type=int,
        default=None,
        help="Maximum raster pixel count guard (default: 40000000).",
    )
    p_render.add_argument(
        "--id-prefix",
        default=None,
        help="XML NCName prefix for SVG ARIA IDs (SVG only).",
    )
    p_render.add_argument(
        "--lang",
        default="en",
        help="BCP 47 language tag emitted in SVG/raster metadata (default: en).",
    )

    # trace subcommand
    p_trace = sub.add_parser(
        "trace",
        help="Trace one or more Java source files and emit lossless modern JSON.",
    )
    p_trace.add_argument(
        "sources",
        nargs="+",
        help=(
            "One or more .java source files (provide all Java source files "
            "needed by the example) or '-' for stdin."
        ),
    )
    p_trace.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output JSON file path (default: stdout).",
    )
    _add_tracing_flags(p_trace)

    # breakpoints subcommand
    p_bp = sub.add_parser(
        "breakpoints",
        help="List executable breakpoint lines in one or more Java source files.",
    )
    p_bp.add_argument(
        "sources",
        nargs="+",
        help=(
            "One or more .java source files (provide all Java source files "
            "needed by the example) or '-' for stdin."
        ),
    )
    p_bp.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit breakpoint metadata as JSON.",
    )
    p_bp.add_argument(
        "--class-path",
        dest="class_path",
        action="append",
        default=[],
        help="Additional classpath entry for Java compilation.",
    )
    p_bp.add_argument(
        "--jdk",
        type=Path,
        default=None,
        help="Explicit JDK 21+ home directory.",
    )
    p_bp.add_argument(
        "--tracer-jar",
        type=Path,
        default=None,
        help="Explicit prebuilt code-tracer.jar path.",
    )
    p_bp.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Cache root directory for provisioned toolchain.",
    )
    p_bp.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Execution timeout in seconds (default: 30).",
    )

    # list subcommand
    p_list = sub.add_parser(
        "list",
        help="List registered formats, layouts, routers, themes, and color modes.",
    )
    p_list.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit registered adapters as JSON.",
    )

    return parser


def _detect_input_format(
    input_specs: Sequence[str],
    explicit: str | None,
) -> Literal["java", "json"]:
    """Determine whether ``input_specs`` are Java source(s) or a JSON trace.

    Args:
        input_specs: Non-empty sequence of file paths or ``"-"``.
        explicit: Optional ``--input-format`` flag value.

    Returns:
        ``"java"`` or ``"json"``.

    Raises:
        ValidationError: If stdin is combined with files, multiple JSON inputs
            are given, Java and JSON extensions are mixed, or format cannot be
            inferred.
    """
    if "-" in input_specs and len(input_specs) > 1:
        raise errors.ValidationError(
            "'-' (stdin) cannot be combined with file path inputs."
        )
    if explicit == "json":
        if len(input_specs) > 1:
            raise errors.ValidationError(
                "JSON rendering accepts only a single input file."
            )
        return "json"
    if explicit == "java":
        return "java"
    if input_specs == ["-"]:
        raise errors.ValidationError(
            "Reading from stdin ('-') requires --input-format java|json."
        )
    if len(input_specs) == 1:
        spec = input_specs[0]
        suffix = Path(spec).suffix.lower()
        if suffix == ".java":
            return "java"
        if suffix == ".json":
            return "json"
        raise errors.ValidationError(
            f"Cannot infer input format from {spec!r}; pass "
            "--input-format java|json."
        )

    suffixes = {Path(spec).suffix.lower() for spec in input_specs}
    if ".json" in suffixes:
        raise errors.ValidationError(
            "Multiple inputs must all be .java source files "
            "(JSON rendering accepts only a single file)."
        )
    if suffixes != {".java"}:
        raise errors.ValidationError(
            "Cannot infer input format for multiple files; pass .java files "
            "or --input-format java."
        )
    return "java"


def _check_no_java_only_flags_on_json(args: argparse.Namespace) -> None:
    """Reject Java-only tracing flags when rendering JSON input.

    Args:
        args: Parsed CLI namespace for ``render``.

    Raises:
        ValidationError: If any Java-only flag was supplied with JSON input.
    """
    violations: list[str] = []
    if args.class_path:
        violations.append("--class-path")
    if args.guest_stdin is not None:
        violations.append("--stdin")
    if args.stdin_file is not None:
        violations.append("--stdin-file")
    if args.type_style is not None:
        violations.append("--type-style")
    if args.remove_main_args is not None:
        violations.append("--remove-main-args/--keep-main-args")
    if args.remove_method_this:
        violations.append("--remove-method-this")
    if args.no_eval_enum_hash:
        violations.append("--no-eval-enum-hash")
    if args.accumulate_breakpoints:
        violations.append("--accumulate-breakpoints")
    if args.max_snapshots is not None:
        violations.append("--max-snapshots")
    if args.inspection is not None:
        violations.append("--inspection")
    if args.jdk is not None:
        violations.append("--jdk")
    if args.tracer_jar is not None:
        violations.append("--tracer-jar")
    if args.timeout is not None:
        violations.append("--timeout")
    if args.cache_dir is not None:
        violations.append("--cache-dir")
    if args.no_cache:
        violations.append("--no-cache")
    if violations:
        joined = ", ".join(violations)
        raise errors.ValidationError(
            f"Java-only flag(s) cannot be used with JSON trace input: {joined}."
        )


def _build_toolchain_and_cache(
    *,
    jdk: Path | None,
    tracer_jar: Path | None,
    cache_dir: Path | None,
    use_cache: bool,
) -> tuple[tracing.Toolchain, tracing.TraceCache | None]:
    """Provision the toolchain and optional disk ``TraceCache``.

    Args:
        jdk: Optional explicit JDK path.
        tracer_jar: Optional explicit tracer JAR path.
        cache_dir: Optional cache root directory.
        use_cache: Whether disk trace caching is enabled.

    Returns:
        Tuple ``(toolchain, trace_cache_or_none)``.
    """
    tc = tracing.ensure_toolchain(
        jdk_home=jdk,
        tracer_jar=tracer_jar,
        cache_dir=cache_dir,
    )
    resolved_cache = (
        cache_dir if cache_dir is not None else tracing.default_cache_dir()
    )
    cache_obj = (
        tracing.TraceCache(resolved_cache / "traces") if use_cache else None
    )
    return (tc, cache_obj)


_BUILTIN_CLI_OUTPUT_FORMATS: frozenset[str] = frozenset((
    "svg",
    "png",
    "webp",
    "jpeg",
))


@dataclass(frozen=True)
class _CustomCliOutputOptions:
    """Minimal ``OutputOptions`` carrier for custom registered CLI formats."""

    format: str
    lang: str = "en"


def _check_no_builtin_only_flags_on_custom(
    args: argparse.Namespace,
    out_fmt: str,
) -> None:
    """Reject built-in-only CLI output flags when targeting a custom format.

    Raises:
        ValidationError: If any built-in-only output flag is supplied.
    """
    disallowed = (
        ("--color-mode", args.color_mode is not None),
        ("--scale", args.scale is not None),
        ("--id-prefix", args.id_prefix is not None),
        ("--background", args.background is not None),
        ("--quality", args.quality is not None),
        ("--lossless/--lossy", args.lossless is not None),
        ("--max-pixels", args.max_pixels is not None),
    )
    bad = [flag for flag, present in disallowed if present]
    if bad:
        raise errors.ValidationError(
            f"Built-in output option(s) {', '.join(bad)} are not supported "
            f"with custom output format {out_fmt!r}."
        )


def _resolve_cli_output_format(
    explicit_fmt: str | None,
    output_path: Path | None,
) -> str:
    """Resolve and cross-check CLI ``--format`` against ``-o`` suffix.

    Args:
        explicit_fmt: Optional ``--format`` argument.
        output_path: Optional ``-o/--output`` path.

    Returns:
        Canonical lowercase output format identifier.

    Raises:
        ValidationError: If ``-o`` has an unrecognized suffix without
            ``--format``, or if explicit ``--format`` disagrees with ``-o``.
    """
    inferred = (
        output.format_from_suffix(output_path)
        if output_path is not None and explicit_fmt is None
        else None
    )
    if explicit_fmt is not None:
        canonical = output.normalize_output_format(explicit_fmt)
        if output_path is not None and output_path.suffix:
            suffix_fmt = output.format_from_suffix(output_path)
            if suffix_fmt is not None and suffix_fmt != canonical:
                raise errors.ValidationError(
                    f"Output format --format={explicit_fmt!r} conflicts with "
                    f"output path suffix {output_path.suffix!r} "
                    f"(implies {suffix_fmt!r})."
                )
        return canonical
    if inferred is not None:
        return inferred
    return "svg"


def _write_stdout_result(result: output.RenderedDiagram) -> None:
    """Write a single ``RenderedDiagram`` to stdout (text or binary buffer).

    Raises:
        ValidationError: If writing binary data to a text-only stdout stream.
    """
    if result.is_text:
        sys.stdout.write(result.text)
        return
    buf = getattr(sys.stdout, "buffer", None)
    if buf is None:
        raise errors.ValidationError(
            f"Cannot write binary {result.format!r} output to a text-only "
            "stdout stream; pass -o/--output <file>."
        )
    buf.write(result.data)
    buf.flush()


def _write_scene_outputs(
    scene: pipeline.RoutedScene,
    *,
    render_cfg: pipeline.RenderConfig,
    output_path: Path | None,
) -> None:
    """Stream scene steps to stdout or disk, reusing final-frame bytes.

    Raises:
        ValidationError: If multiple steps target stdout without ``-o``.
    """
    total = len(scene.diagrams)
    if total > 1 and output_path is None:
        raise errors.ValidationError(
            f"Resolved {total} steps; multi-step output requires "
            "-o/--output <file>."
        )
    if total == 1:
        result = pipeline.render_scene_step(
            scene,
            0,
            theme=render_cfg.theme,
            options=render_cfg.output,
            theme_registry=render_cfg.theme_registry,
            output_registry=render_cfg.output_registry,
            step_id_suffix=False,
        )
        if output_path is None:
            _write_stdout_result(result)
        else:
            result.save(output_path)
        return

    assert output_path is not None
    output_path.parent.mkdir(parents=True, exist_ok=True)
    stem = output_path.stem
    last_data: bytes = b""
    final_suffix = output_path.suffix
    for idx, result in enumerate(
        pipeline.iter_scene_steps(
            scene,
            theme=render_cfg.theme,
            options=render_cfg.output,
            theme_registry=render_cfg.theme_registry,
            output_registry=render_cfg.output_registry,
            step_id_suffix=True,
        )
    ):
        suffix = output_path.suffix or result.extension
        final_suffix = suffix
        step_path = output_path.parent / f"{stem}.{idx}{suffix}"
        step_path.write_bytes(result.data)
        last_data = result.data
    final_path = (
        output_path
        if output_path.suffix
        else output_path.parent / f"{stem}{final_suffix}"
    )
    final_path.write_bytes(last_data)


def _read_input_text(spec: str) -> str:
    """Read UTF-8 text from a file path or ``sys.stdin`` when ``spec == '-'``.

    Args:
        spec: File path or ``"-"``.

    Returns:
        UTF-8 text contents.

    Raises:
        ValidationError: If the file does not exist.
    """
    if spec == "-":
        return sys.stdin.read()
    path = Path(spec)
    if not path.is_file():
        raise errors.ValidationError(f"Input file does not exist: {path}")
    return path.read_text(encoding="utf-8")


def _read_java_cli_sources(specs: Sequence[str]) -> str:
    """Read one or more Java CLI inputs into a single tracer source string.

    Args:
        specs: Non-empty sequence of ``.java`` file paths or ``["-"]``.

    Returns:
        Single-file Java source text or encoded multi-file source bundle.

    Raises:
        ValidationError: If ``"-"`` is mixed with files or any input file is
            missing or invalid.
    """
    if "-" in specs:
        if len(specs) > 1:
            raise errors.ValidationError(
                "'-' (stdin) cannot be combined with file path inputs."
            )
        return sys.stdin.read()
    return tracing.coerce_java_source([Path(spec) for spec in specs])


def _handle_render(args: argparse.Namespace) -> int:
    """Execute the ``pycodevis render`` subcommand.

    Args:
        args: Parsed CLI namespace.

    Returns:
        Process exit status code.

    Raises:
        ValidationError: If CLI flags conflict or multi-step output targets
            stdout.
    """
    fmt = _detect_input_format(args.inputs, args.input_format)
    if fmt == "json":
        _check_no_java_only_flags_on_json(args)
    elif args.inputs == ["-"] and args.guest_stdin is not None:
        raise errors.ValidationError(
            "Cannot read Java source from '-' and supply --stdin at once."
        )

    multi_requested = bool(
        args.all_breakpoints
        or args.accumulate_breakpoints
        or (args.breakpoints is not None and len(set(args.breakpoints)) > 1)
    )
    if multi_requested and args.output is None:
        raise errors.ValidationError(
            "Multi-step rendering (-a, multiple -b, or "
            "--accumulate-breakpoints) requires -o/--output <file>."
        )

    # Validate output format, options, optional raster deps, and adapters
    # BEFORE Java toolchain provisioning or tracing.
    out_fmt = _resolve_cli_output_format(args.output_format, args.output)
    out_renderer = output.get_output_renderer(out_fmt)
    if out_fmt in _BUILTIN_CLI_OUTPUT_FORMATS:
        out_opts: output.OutputOptions = output.output_options_for(
            out_fmt,
            color_mode=args.color_mode,
            scale=args.scale,
            id_prefix=args.id_prefix,
            lang=args.lang,
            background=args.background,
            quality=args.quality,
            lossless=args.lossless,
            max_pixels=args.max_pixels,
        )
    else:
        _check_no_builtin_only_flags_on_custom(args, out_fmt)
        out_opts = _CustomCliOutputOptions(format=out_fmt, lang=args.lang)
    out_renderer.check_available()
    layout.get_layout(args.layout)
    routing.get_router(args.router)
    themes.get_theme(args.theme)

    prefixes = (
        tuple(args.strip_type_prefixes)
        if args.strip_type_prefixes is not None
        else ("java.lang.",)
    )
    router_spec: str | routing.RoutingAlgorithm = args.router
    if args.no_join_arrows:
        if args.router == "orthogonal":
            router_spec = routing.OrthogonalRouter(join_arrows=False)
        elif args.router == "curved":
            router_spec = routing.CurvedRouter(join_arrows=False)

    render_cfg = pipeline.RenderConfig(
        model_options=model.ModelOptions(
            string_style=args.string_style,
            array_orientation=args.array_orientation,
            alternate_array_orientations=args.alternate_array_orientations,
            array_orientations=tuple(args.array_orientations),
            include_types=not args.no_types,
            strip_type_prefixes=prefixes,
            include_enum_static_fields=args.include_enum_static_fields,
            include_unreachable_heap_objects=(
                args.include_unreachable_heap_objects
            ),
        ),
        measure_options=measure.MeasureOptions(
            include_types=not args.no_types,
            text_memory_labels=args.text_memory_labels,
        ),
        output=out_opts,
        layout=args.layout,
        router=router_spec,
        theme=args.theme,
    )

    if fmt == "json":
        raw_text = _read_input_text(args.inputs[0])
        trace = model.parse_modern_trace(raw_text)
        selected = model.select_steps(
            trace,
            breakpoints=args.breakpoints,
            all_steps=bool(args.all_breakpoints),
        )
    else:
        raw_text = _read_java_cli_sources(args.inputs)
        tc, cache_obj = _build_toolchain_and_cache(
            jdk=args.jdk,
            tracer_jar=args.tracer_jar,
            cache_dir=args.cache_dir,
            use_cache=not args.no_cache,
        )
        trace_opts = pipeline.TraceOptions(
            toolchain=tc,
            cache=cache_obj,
            class_path=tuple(args.class_path or ()),
            stdin=args.guest_stdin,
            stdin_file=args.stdin_file,
            type_style=args.type_style or "simple",
            remove_main_args=(
                True if args.remove_main_args is None else args.remove_main_args
            ),
            remove_method_this=bool(args.remove_method_this),
            eval_enum_hash=not args.no_eval_enum_hash,
            max_snapshots=(
                1000 if args.max_snapshots is None else args.max_snapshots
            ),
            inspection=args.inspection or "TRUSTED",
            timeout_secs=30.0 if args.timeout is None else args.timeout,
        )
        trace = pipeline.trace_java(
            raw_text,
            breakpoints=args.breakpoints,
            all_breakpoints=bool(args.all_breakpoints),
            accumulate_breakpoints=bool(args.accumulate_breakpoints),
            options=trace_opts,
        )
        selected = model.select_steps(
            trace,
            breakpoints=args.breakpoints,
            all_steps=bool(args.all_breakpoints or args.accumulate_breakpoints),
        )

    scene = pipeline.build_routed_scene(selected, render_cfg)
    _write_scene_outputs(scene, render_cfg=render_cfg, output_path=args.output)
    return 0


def _handle_trace(args: argparse.Namespace) -> int:
    """Execute the ``pycodevis trace`` subcommand.

    Args:
        args: Parsed CLI namespace.

    Returns:
        Process exit status code.

    Raises:
        ValidationError: If stdin source conflicts with ``--stdin``.
    """
    if args.sources == ["-"] and args.guest_stdin is not None:
        raise errors.ValidationError(
            "Cannot read Java source from '-' and supply --stdin at once."
        )
    source_text = _read_java_cli_sources(args.sources)
    tc, cache_obj = _build_toolchain_and_cache(
        jdk=args.jdk,
        tracer_jar=args.tracer_jar,
        cache_dir=args.cache_dir,
        use_cache=not args.no_cache,
    )
    raw = tracing.trace_java_raw(
        source_text,
        toolchain=tc,
        cache=cache_obj,
        breakpoints=args.breakpoints,
        all_breakpoints=bool(args.all_breakpoints),
        accumulate_breakpoints=bool(args.accumulate_breakpoints),
        class_path=tuple(args.class_path or ()),
        stdin=args.guest_stdin,
        stdin_file=args.stdin_file,
        type_style=args.type_style or "simple",
        remove_main_args=(
            True if args.remove_main_args is None else args.remove_main_args
        ),
        remove_method_this=bool(args.remove_method_this),
        eval_enum_hash=not args.no_eval_enum_hash,
        max_snapshots=(
            1000 if args.max_snapshots is None else args.max_snapshots
        ),
        inspection=args.inspection or "TRUSTED",
        timeout_secs=30.0 if args.timeout is None else args.timeout,
    )
    payload = json.dumps(raw, indent=2, ensure_ascii=False) + "\n"
    if args.output is None:
        sys.stdout.write(payload)
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    return 0


def _handle_breakpoints(args: argparse.Namespace) -> int:
    """Execute the ``pycodevis breakpoints`` subcommand.

    Args:
        args: Parsed CLI namespace.

    Returns:
        Process exit status code.
    """
    source_text = _read_java_cli_sources(args.sources)
    tc = tracing.ensure_toolchain(
        jdk_home=args.jdk,
        tracer_jar=args.tracer_jar,
        cache_dir=args.cache_dir,
    )
    bps = tracing.list_breakpoints(
        source_text,
        toolchain=tc,
        class_path=tuple(args.class_path or ()),
        timeout_secs=args.timeout,
    )
    if args.as_json:
        payload = [
            {
                "line": bp.line,
                "file": bp.file,
                "method": bp.method,
            }
            for bp in bps
        ]
        sys.stdout.write(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        )
    else:
        for bp in bps:
            loc = f"{bp.file}:{bp.line}" if bp.file else str(bp.line)
            suffix = f" ({bp.method})" if bp.method else ""
            sys.stdout.write(f"{loc}{suffix}\n")
    return 0


def _handle_list(args: argparse.Namespace) -> int:
    """Execute the ``pycodevis list`` subcommand.

    Args:
        args: Parsed CLI namespace.

    Returns:
        Process exit status code.
    """
    data = {
        "formats": list(output.list_output_formats()),
        "layouts": list(layout.list_layouts()),
        "routers": list(routing.list_routers()),
        "themes": list(themes.list_themes()),
        "color_modes": list(themes.COLOR_MODES),
    }
    if args.as_json:
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
    else:
        sys.stdout.write(f"Formats:     {', '.join(data['formats'])}\n")
        sys.stdout.write(f"Layouts:     {', '.join(data['layouts'])}\n")
        sys.stdout.write(f"Routers:     {', '.join(data['routers'])}\n")
        sys.stdout.write(f"Themes:      {', '.join(data['themes'])}\n")
        sys.stdout.write(f"Color modes: {', '.join(data['color_modes'])}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning an integer exit status.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` on success, non-zero on error.
    """
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if args.command == "render":
            return _handle_render(args)
        if args.command == "trace":
            return _handle_trace(args)
        if args.command == "breakpoints":
            return _handle_breakpoints(args)
        if args.command == "list":
            return _handle_list(args)
        parser.error(f"Unknown command: {args.command!r}")
    except (errors.PyCodeVisError, ValueError) as exc:
        sys.stderr.write(f"pycodevis: error: {exc}\n")
        return 1
    return 0
