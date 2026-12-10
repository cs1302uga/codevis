"""Command-line interface for ``cs1302-pycodevis`` (``pycodevis``).

Exposes ``render``, ``trace``, ``breakpoints``, and ``list`` subcommands built
strictly on stdlib ``argparse``.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pycodevis import (
    errors,
    layout,
    measure,
    model,
    pipeline,
    routing,
    svg,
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
        type=int,
        default=None,
        help="1-based Java breakpoint line number (repeatable).",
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
            "Generate accessible SVG memory diagrams from Java source files "
            "or modern cs1302-tracer JSON traces."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # render subcommand
    p_render = sub.add_parser(
        "render",
        help="Render a Java source file or modern trace JSON to SVG.",
    )
    p_render.add_argument(
        "input",
        help="Input .java file, .json modern trace, or '-' for stdin.",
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
            "Output .svg file path (omit for stdout on single-step renders; "
            "multi-step renders write stem.0.svg, ..., stem.svg)."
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
        default="adaptive",
        help="SVG color mode (default: adaptive).",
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
        "--scale",
        type=float,
        default=1.0,
        help="Outer SVG width/height scale factor (default: 1.0).",
    )
    p_render.add_argument(
        "--id-prefix",
        default="",
        help="XML NCName prefix for SVG ARIA IDs.",
    )
    p_render.add_argument(
        "--lang",
        default="en",
        help="BCP 47 language tag emitted on SVG root (default: en).",
    )

    # trace subcommand
    p_trace = sub.add_parser(
        "trace",
        help="Trace a Java source file and emit lossless modern JSON.",
    )
    p_trace.add_argument(
        "source",
        help="Input .java file path or '-' for stdin.",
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
        help="List executable breakpoint lines in a Java source file.",
    )
    p_bp.add_argument(
        "source",
        help="Input .java file path or '-' for stdin.",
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
        help="List registered layouts, routers, themes, and color modes.",
    )
    p_list.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit registered adapters as JSON.",
    )

    return parser


def _detect_input_format(
    input_spec: str,
    explicit: str | None,
) -> Literal["java", "json"]:
    """Determine whether ``input_spec`` is Java source or modern trace JSON.

    Args:
        input_spec: File path or ``"-"``.
        explicit: Optional ``--input-format`` flag value.

    Returns:
        ``"java"`` or ``"json"``.

    Raises:
        ValidationError: If stdin lacks ``--input-format`` or the extension is
            unrecognized.
    """
    if explicit in {"java", "json"}:
        return explicit
    if input_spec == "-":
        raise errors.ValidationError(
            "Reading from stdin ('-') requires --input-format java|json."
        )
    suffix = Path(input_spec).suffix.lower()
    if suffix == ".java":
        return "java"
    if suffix == ".json":
        return "json"
    raise errors.ValidationError(
        f"Cannot infer input format from {input_spec!r}; pass "
        "--input-format java|json."
    )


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


def _write_multi_step_svgs(svgs: Sequence[str], output_path: Path) -> None:
    """Write ``stem.0.svg``, ..., plus final ``stem.svg`` for multi-step output.

    Args:
        svgs: Non-empty sequence of SVG documents.
        output_path: Base output ``.svg`` file path.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    suffix = output_path.suffix or ".svg"
    stem = output_path.stem
    for idx, doc in enumerate(svgs):
        step_path = output_path.parent / f"{stem}.{idx}{suffix}"
        step_path.write_text(doc, encoding="utf-8")
    output_path.write_text(svgs[-1], encoding="utf-8")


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
    fmt = _detect_input_format(args.input, args.input_format)
    if fmt == "json":
        _check_no_java_only_flags_on_json(args)
    elif args.input == "-" and args.guest_stdin is not None:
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
            "--accumulate-breakpoints) requires -o/--output <file.svg>."
        )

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
        ),
        measure_options=measure.MeasureOptions(
            include_types=not args.no_types,
            text_memory_labels=args.text_memory_labels,
        ),
        svg_options=svg.SvgOptions(
            color_mode=args.color_mode,
            scale=args.scale,
            id_prefix=args.id_prefix,
            lang=args.lang,
        ),
        layout=args.layout,
        router=router_spec,
        theme=args.theme,
    )

    raw_text = _read_input_text(args.input)
    if fmt == "json":
        trace = model.parse_modern_trace(raw_text)
        svgs = pipeline.render_trace_steps(
            trace,
            breakpoints=args.breakpoints,
            all_steps=bool(args.all_breakpoints),
            config=render_cfg,
        )
    else:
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
        svgs = pipeline.render_java_steps(
            raw_text,
            breakpoints=args.breakpoints,
            all_breakpoints=bool(args.all_breakpoints),
            accumulate_breakpoints=bool(args.accumulate_breakpoints),
            trace_options=trace_opts,
            render_config=render_cfg,
        )

    if len(svgs) > 1 and args.output is None:
        raise errors.ValidationError(
            f"Resolved {len(svgs)} steps; multi-step SVG output requires "
            "-o/--output <file.svg>."
        )

    if args.output is None:
        sys.stdout.write(svgs[0])
    elif len(svgs) == 1:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(svgs[0], encoding="utf-8")
    else:
        _write_multi_step_svgs(svgs, args.output)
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
    if args.source == "-" and args.guest_stdin is not None:
        raise errors.ValidationError(
            "Cannot read Java source from '-' and supply --stdin at once."
        )
    source_text = _read_input_text(args.source)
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
    source_text = _read_input_text(args.source)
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
            suffix = f" ({bp.method})" if bp.method else ""
            sys.stdout.write(f"{bp.line}{suffix}\n")
    return 0


def _handle_list(args: argparse.Namespace) -> int:
    """Execute the ``pycodevis list`` subcommand.

    Args:
        args: Parsed CLI namespace.

    Returns:
        Process exit status code.
    """
    data = {
        "layouts": list(layout.list_layouts()),
        "routers": list(routing.list_routers()),
        "themes": list(themes.list_themes()),
        "color_modes": list(themes.COLOR_MODES),
    }
    if args.as_json:
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
    else:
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
