"""Run trusted Java programs or draw recorded steps without a JDK."""

import argparse
import contextlib
import dataclasses
import importlib.metadata
import json
import os
import pathlib
import shlex
import sys
import tempfile

import codevis_core as core
import codevis_renderer_memory_map as maps
import codevis_tracer_java as java
from codevis_core import native

import codevis
from codevis import _java_export, _jobs, _preview, _standalone


def _budget(argument: str) -> int | None:
    """Parses an explicit standalone tracing limit.

    Args:
        argument: Decimal CLI value in the option's units.

    Returns:
        A finite budget or None for zero.

    Raises:
        argparse.ArgumentTypeError: The argument is not a nonnegative integer.
    """
    if not argument.isdecimal():
        raise argparse.ArgumentTypeError("expected a nonnegative integer")
    return int(argument) or None


def _heap(argument: str) -> int:
    """Validates a numeric heap before preparing any job resources.

    Args:
        argument: Decimal maximum in MiB.

    Returns:
        A positive heap size in MiB.

    Raises:
        argparse.ArgumentTypeError: The heap size is invalid.
    """
    if not argument.isdecimal() or not 0 < int(argument) < 2**31:
        raise argparse.ArgumentTypeError("expected a positive heap size in MiB")
    return int(argument)


def _guest_heap(argument: str) -> int | str:
    """Parses the guest-only request for JVM heap sizing.

    Args:
        argument: Heap maximum in MiB or jvm-default.

    Returns:
        The requested maximum or the literal jvm-default.

    Raises:
        argparse.ArgumentTypeError: The numeric maximum is malformed.
    """
    return argument if argument == "jvm-default" else _heap(argument)


def _parser(*, is_standalone: bool = False) -> argparse.ArgumentParser:
    """Builds the command parser without configuring a JDK.

    Args:
        is_standalone: Offer the standalone budgets and role-specific heaps.

    Returns:
        A parser with the same budgets as the Python entry points.
    """
    parser = argparse.ArgumentParser(prog="codevis", allow_abbrev=False)
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {importlib.metadata.version('codevis')}",
    )
    commands = parser.add_subparsers(dest="command")
    cache = commands.add_parser(
        "cache",
        allow_abbrev=False,
        help="Manage cached executions without Java.",
    )
    actions = cache.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("list", "Show execution keys, integrity and storage usage."),
        ("remove", "Remove one execution by its full key."),
        ("clear", "Remove all entries from this cache."),
    ):
        action = actions.add_parser(name, allow_abbrev=False, help=help_text)
        action.add_argument("--cache-dir", type=pathlib.Path, required=True)
        if name == "remove":
            action.add_argument("key", help="Full key from codevis cache list.")
        if name == "list":
            action.add_argument("--json", action="store_true")
    engine = "the standalone tracer" if is_standalone else "CODEVIS_PREVIEW_JAR"
    trace = commands.add_parser(
        "trace",
        allow_abbrev=False,
        help="Run one trusted Java program.",
        description=f"Trace trusted Java sources with {engine}. "
        "Pass guest arguments after --. This command runs unsandboxed code.",
    )
    visual = commands.add_parser(
        "visualize",
        allow_abbrev=False,
        help="Run a trusted Java program once and draw a step.",
        description=f"Run trusted Java with {engine}. "
        "Pass guest arguments after --. This command runs unsandboxed code.",
    )
    redraw = commands.add_parser(
        "render",
        allow_abbrev=False,
        help="Draw a saved trace without running a guest.",
    )
    redraw.add_argument(
        "files",
        nargs=1,
        type=pathlib.Path,
        metavar="TRACE",
        help="Native or modern trace, or - for stdin.",
    )
    redraw.set_defaults(stdin=None)
    for command in (redraw, visual):
        command.add_argument(
            "--step",
            type=int,
            default=1,
            help="One-based step number (default: 1).",
        )
        command.add_argument(
            "--theme", choices=("light", "dark"), default="light"
        )
        command.add_argument(
            "--layout", choices=("desktop", "compact"), default="desktop"
        )
        command.add_argument(
            "--width", type=int, help="Desktop width in CSS pixels."
        )
        command.add_argument("--format", choices=("svg", "png"))
        command.add_argument("--allow-incomplete", action="store_true")
    locations = commands.add_parser(
        "breakpoints",
        allow_abbrev=False,
        help="List executable Java lines without running the program.",
    )
    inventory = commands.add_parser(
        "list", allow_abbrev=False, help="List bundled choices without Java."
    )
    inventory.set_defaults(files=(), stdin=None)
    locations.set_defaults(stdin=None)
    for command in (trace, visual, redraw, locations, inventory):
        command.add_argument(
            "-o", "--output", default="-", help="Default: stdout."
        )
        command.add_argument("--force", action="store_true")
    for command in (locations, inventory):
        command.add_argument("--json", action="store_true")
    for command in (trace, visual, locations):
        command.add_argument("files", nargs="+", type=pathlib.Path)
        command.add_argument("--main-class")
        roots = command.add_mutually_exclusive_group()
        roots.add_argument(
            "--no-source-discovery",
            action="store_true",
            help="Compile only the named files. Required for preview reuse.",
        )
        roots.add_argument("--source-root", type=pathlib.Path, action="append")
    for command in (trace, visual):
        command.add_argument(
            "--stdin", metavar="FILE", help="Use - to read stdin."
        )
        command.add_argument(
            "--cache",
            choices=("off", "reuse", "refresh"),
            default="off",
            help="Run fresh (default), reuse a match or refresh the cache.",
        )
        command.add_argument(
            "--cache-dir",
            type=pathlib.Path,
            help="Private directory for reuse or refresh.",
        )
    trace.add_argument(
        "--format", choices=("codevis", "modern"), default="codevis"
    )
    trace.add_argument("--allow-lossy", action="store_true")
    defaults = codevis.TraceOptions()
    for command in (trace, visual, locations):
        command.add_argument(
            "--compiler-heap-mib",
            type=_heap,
            default=defaults.compiler_heap_mib,
            help="Compiler heap maximum in MiB (default: 512).",
        )
    for command in (trace, visual):
        command.add_argument(
            "--guest-heap-mib",
            default=defaults.guest_heap_mib,
            type=_guest_heap if is_standalone else _heap,
            help=(
                "Guest heap maximum in MiB or jvm-default (default: 512)."
                if is_standalone
                else "Guest maximum in MiB. Preview requires the same numeric "
                "limit as --compiler-heap-mib (default: 512)."
            ),
        )
        if is_standalone:
            command.add_argument(
                "--worker-heap-mib",
                default=512,
                type=_heap,
                help="Declaration worker heap maximum in MiB (default: 512).",
            )
    for key in _preview.LIMITS:
        targets = [trace, visual]
        if key in ("max_source_files", "max_source_bytes") or (
            key == "timeout_ms" and not is_standalone
        ):
            targets.append(locations)
        for command in targets:
            can_disable_limit = is_standalone and command is not locations
            command.add_argument(
                "--" + key.replace("_", "-"),
                type=_budget if can_disable_limit else int,
                default=getattr(defaults, key),
                help="Default: %(default)s."
                + (" Zero disables this limit." if can_disable_limit else ""),
            )
    return parser


def _destination(args: argparse.Namespace) -> pathlib.Path | None:
    """Rejects known conflicts before launching the guest.

    Args:
        args: Parsed command.

    Returns:
        The intended output path, or None for stdout.

    Raises:
        OSError: A file cannot be created safely or aliases an input.
    """
    if args.output == "-":
        return None
    target = pathlib.Path(args.output)
    if not target.parent.is_dir() or not os.access(target.parent, os.W_OK):
        raise OSError(f"Cannot write in {target.parent}")
    if target.is_symlink() or target.exists():
        if not args.force or target.is_symlink() or not target.is_file():
            raise OSError(
                f"Cannot replace {target}. Use --force for regular files"
            )
        inputs = list(args.files)
        if args.stdin and args.stdin != "-":
            inputs.append(pathlib.Path(args.stdin))
        if os.environ.get("CODEVIS_PREVIEW_JAR"):
            inputs.append(pathlib.Path(os.environ["CODEVIS_PREVIEW_JAR"]))
        if target.suffix.lower() == ".java" or any(
            input_path.exists() and target.samefile(input_path)
            for input_path in inputs
        ):
            raise OSError(f"Refusing to overwrite input {target}")
    return target


def _write(
    payload: bytes, target: pathlib.Path | None, should_overwrite: bool
) -> None:
    """Flushes stdout or publishes a staged file without partial replacement.

    Args:
        payload: Complete document or image bytes.
        target: File path or None for stdout.
        should_overwrite: Allow replacing an existing destination.

    Raises:
        BrokenPipeError: The stdout consumer closed the pipe.
        BlockingIOError: Standard output stopped accepting bytes.
        OSError: Delivery failed.
    """
    if target is None:
        try:
            remaining = memoryview(payload)
            while remaining:
                written = sys.stdout.buffer.write(remaining)
                if not written:
                    raise BlockingIOError("Standard output made no progress")
                remaining = remaining[written:]
            sys.stdout.buffer.flush()
        except OSError:
            # A second failed flush at shutdown would replace exit status 3
            # with 120. Preserve the first error even on descriptorless streams.
            with contextlib.suppress(OSError), open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), sys.stdout.fileno())
            raise
        return
    with tempfile.NamedTemporaryFile(
        dir=target.parent, delete_on_close=False
    ) as stage:
        stage.write(payload)
        stage.close()
        if should_overwrite:
            os.replace(stage.name, target)
        else:
            os.link(stage.name, target)


def _recover(
    trace: core.Trace,
    target: pathlib.Path | None,
    *,
    step: int = 1,
    native_bytes: bytes | None = None,
) -> None:
    """Attempts one private native save without rerunning a guest.

    Args:
        trace: Validated observations from the original execution.
        target: Requested file or None when writing to stdout.
        step: Preferred snapshot for the suggested retry.
        native_bytes: Original native bytes when already prepared for delivery.
    """
    if native_bytes is None:
        native_bytes = native.dumps(trace)
    folders = [None] if target is None else [target.parent, None]
    for folder in folders:
        try:
            with contextlib.ExitStack() as cleanup:
                with tempfile.NamedTemporaryFile(
                    dir=folder,
                    prefix="codevis-",
                    suffix=".trace.json",
                    delete=False,
                ) as recovery:
                    # Windows requires closing the handle before removal.
                    path = pathlib.Path(recovery.name)
                    cleanup.callback(path.unlink, missing_ok=True)
                    recovery.write(native_bytes)
                cleanup.pop_all()
        except OSError as exc:
            print(f"Recovery failed: {exc}", file=sys.stderr)
            continue
        print(
            f"Recovered native trace at {recovery.name}. "
            "It may contain source and input.",
            file=sys.stderr,
        )
        decision = trace.render_decision(
            supported=maps.supports(trace.language)
        )
        if decision in (
            core.RenderDecision.RENDER,
            core.RenderDecision.NEEDS_PERMISSION,
        ):
            absolute = str(path.absolute())
            # PowerShell escapes an embedded apostrophe by doubling it.
            quoted = (
                "'" + absolute.replace("'", "''") + "'"
                if os.name == "nt"
                else shlex.quote(absolute)
            )
            command = f"codevis render {quoted}"
            if 1 < step <= len(trace.steps):
                command += f" --step {step}"
            if decision == core.RenderDecision.NEEDS_PERMISSION:
                command += " --allow-incomplete"
            print(f"Retry: {command}", file=sys.stderr)
        return


def _losses(trace: core.Trace) -> list[str]:
    """Lists facts a bare modern document cannot carry.

    Args:
        trace: Native observations from the same request.

    Returns:
        Safeguards and stream evidence absent from the engine's JSON.
    """
    losses = []
    if trace.completeness == "incomplete":
        losses.append("incomplete capture")
    if trace.stop_reason:
        losses.append(trace.stop_reason)
    if trace.guest_outcome.kind == "uncaught_exception":
        losses.append("uncaught guest exception")
    if trace.guest_outcome.exit_code is not None:
        losses.append("guest exit code")
    for name in ("stdout", "stderr"):
        stream = getattr(trace, name)
        if stream.truncated:
            losses.append(f"{name} truncation")
        visible = trace.output(name, len(trace.steps)) if trace.steps else ""
        if trace.output(name) != visible:
            losses.append(f"final {name} after the last step")
    return losses


def _report(
    args: argparse.Namespace,
    target: pathlib.Path | None,
    result: codevis.BreakpointResult | None = None,
) -> int:
    """Delivers a component list or successful compilation as text or JSON.

    Args:
        args: Parsed output and format options.
        target: Destination or None for stdout.
        result: Discovery outcome, omitted for the component list.

    Returns:
        Zero for delivery, one for discovery failure or three for output errors.
    """
    if result is None:
        choices = {
            "tracers": codevis.tracers(),
            "renderers": codevis.renderers(),
        }
        text = (
            json.dumps(choices)
            if args.json
            else "\n".join(
                f"{kind.title()}: {', '.join(names)}"
                for kind, names in choices.items()
            )
        )
    else:
        for message in result.diagnostics:
            print(message, file=sys.stderr)
        if result.failure:
            print(f"codevis: {result.failure}", file=sys.stderr)
            return 1
        text = (
            json.dumps([dataclasses.asdict(loc) for loc in result.locations])
            if args.json
            else "\n".join(
                f"{loc.file or '<source>'}:{loc.line}"
                for loc in result.locations
            )
        )
    try:
        _write((text + "\n" if text else "").encode(), target, args.force)
    except OSError as exc:
        print(f"Output failed: {exc}", file=sys.stderr)
        return 3
    return 0


def _image_format(args: argparse.Namespace, target: pathlib.Path | None) -> str:
    """Validates drawing options and resolves the format before execution.

    Args:
        args: Parsed image command.
        target: File path or None for stdout.

    Returns:
        The explicit or inferred format, defaulting to SVG.

    Raises:
        ValueError: The format conflicts with the file or settings are invalid.
        IndexError: The requested step is not positive.
    """
    maps.validate_options(
        args.step, args.theme, args.layout, args.width, args.allow_incomplete
    )
    suffix = target.suffix.lower().lstrip(".") if target else ""
    if suffix in ("svg", "png"):
        if args.format and args.format != suffix:
            raise ValueError("Image format conflicts with output extension")
        return suffix
    return args.format or "svg"


def _draw(
    args: argparse.Namespace, trace: core.Trace, target: pathlib.Path | None
) -> int:
    """Draws one image and recovers the visualization trace on failure.

    Args:
        args: Validated display settings and image format.
        trace: A saved or newly captured trace.
        target: File path or None for stdout.

    Returns:
        Zero on delivery or three on a skip or failure.

    Raises:
        KeyboardInterrupt: Interrupted while drawing or delivering the image.
        IndexError: The step is outside a saved trace.
    """
    try:
        result = codevis.render(
            trace,
            step=args.step,
            theme=args.theme,
            layout=args.layout,
            width=args.width,
            allow_incomplete=args.allow_incomplete,
        )
        for limitation in result.limitations:
            print(limitation, file=sys.stderr)
        if result.image is None:
            print(f"Drawing {result.status}: {result.reason}", file=sys.stderr)
        else:
            image = result.image
            payload = (
                image.to_png() if args.format == "png" else image.svg.encode()
            )
            _write(payload, target, args.force)
            return 0
    except KeyboardInterrupt:
        if args.command == "visualize":
            _recover(trace, target, step=args.step)
        raise
    except IndexError as exc:
        if args.command == "render":
            raise
        print(f"Drawing skipped: {exc}", file=sys.stderr)
    except (OSError, ValueError) as exc:
        print(f"Image output failed: {exc}", file=sys.stderr)
    if args.command == "visualize":
        _recover(trace, target, step=args.step)
    return 3


def _maintenance(args: argparse.Namespace) -> str:
    """Inspects or removes stored executions without loading the preview JDK.

    Args:
        args: Parsed cache subcommand and private directory.

    Returns:
        A metadata report or removal count suitable for stdout.

    Raises:
        ValueError: The key or directory is invalid.
        OSError: Cache access failed.
    """
    if args.action == "remove":
        removed = codevis.remove_cache_entry(args.cache_dir, args.key)
        return "Removed 1 entry." if removed else "No matching entry."
    if args.action == "clear":
        return f"Entries removed: {codevis.clear_cache(args.cache_dir)}"
    entries = codevis.inspect_cache(args.cache_dir)
    total = sum(e.size_bytes for e in entries)
    if args.json:
        return json.dumps(
            {
                "entries": [dataclasses.asdict(e) for e in entries],
                "total_bytes": total,
            }
        )
    lines = [f"{e.key}  {e.size_bytes} bytes  {e.status}" for e in entries]
    lines.append(f"Entries: {len(entries)}   Total: {total} bytes")
    return "\n".join(lines)


def _execute(
    args: argparse.Namespace, guest: list[str], tracer: _jobs.Tracer | None
) -> int:
    """Dispatches a validated request and delivers its primary output.

    Args:
        args: Parsed command options.
        guest: Arguments following the separator, unchanged.
        tracer: Optional engine for trace and visualize requests.

    Returns:
        Zero on success, one on execution failure, three on output failure
        or 130 after an interrupted trace delivery.

    Raises:
        OSError: A required input could not be read.
        ValueError: Configuration or source selection failed.
        KeyboardInterrupt: Interrupted during execution or drawing.
    """
    if args.command == "cache":
        report = _maintenance(args)
        try:
            _write((report + "\n").encode(), None, False)
        except OSError as exc:
            print(f"Output failed: {exc}", file=sys.stderr)
            return 3
        return 0
    try:
        target = _destination(args)
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 3
    if args.command == "list":
        return _report(args, target)
    if args.command in ("render", "visualize"):
        args.format = _image_format(args, target)
    if args.command == "visualize" and not maps.supports("java"):
        print("Renderer does not support java snapshots", file=sys.stderr)
        return 3
    if args.command == "render":
        path = args.files[0]
        saved = (
            core.loads(sys.stdin.buffer.read())
            if str(path) == "-"
            else core.load(path)
        )
        return _draw(args, saved, target)
    stdin = ""
    if args.stdin is not None:
        stdin = (
            sys.stdin.buffer.read()
            if args.stdin == "-"
            else pathlib.Path(args.stdin).read_bytes()
        ).decode()
    roots = (
        ()
        if args.no_source_discovery
        else (args.source_root or _preview.neighbor_roots(tuple(args.files)))
    )
    options = codevis.TraceOptions(
        source_roots=roots,
        **{
            key: getattr(args, key)
            for key in (*_preview.LIMITS, "compiler_heap_mib", "guest_heap_mib")
            if hasattr(args, key)
        },
    )
    job = codevis.Job.from_files(
        args.files,
        main_class=args.main_class,
        stdin=stdin,
        args=guest,
        options=options,
    )
    if args.command == "breakpoints":
        if tracer is _standalone.trace:
            with codevis.Session(tracer=tracer) as session:
                return _report(args, target, session.breakpoints(job))
        return _report(args, target, codevis.breakpoints(job))
    with codevis.Session(
        tracer=tracer,
        cache=args.cache,
        cache_dir=args.cache_dir,
        worker_heap_mib=getattr(args, "worker_heap_mib", 512),
    ) as session:
        result = session.trace(job)
    action = "cache hit" if result.cached else "fresh request"
    print(f"codevis: {action} (cache {args.cache})", file=sys.stderr)
    for message in result.diagnostics:
        print(message, file=sys.stderr)
    if result.failure:
        print(f"codevis: {result.failure}", file=sys.stderr)
    if args.command == "visualize":
        if result.trace is None:
            return 1
        status = _draw(args, result.trace, target)
        return status or (1 if result.failure else 0)
    native_bytes = None
    try:
        if args.format == "modern" and result._java_facts is not None:
            payload = _java_export.encode(
                result.trace, result._java_facts, "modern"
            )
        elif result.trace is None:
            return 1
        elif args.format == "modern":
            if result.cached and tracer is not None:
                message = "Missing original Java job facts for modern export"
                cause_error = _java_export.unknown_thread_cause(result.trace)
                if cause_error:
                    message += f" ({cause_error})"
                raise OSError(message)
            losses = _losses(result.trace)
            if losses:
                print("Modern JSON loses " + ", ".join(losses), file=sys.stderr)
                if not args.allow_lossy:
                    raise OSError("Refusing lossy export without --allow-lossy")
            if result._modern is None:
                raise OSError("No original modern document is available")
            payload = result._modern
        else:
            native_bytes = payload = native.dumps(result.trace)
        _write(payload, target, args.force)
    except (OSError, java.ExportError, KeyboardInterrupt) as exc:
        print(f"Trace delivery failed: {exc}", file=sys.stderr)
        if result.trace is not None:
            _recover(result.trace, target, native_bytes=native_bytes)
        return 130 if isinstance(exc, KeyboardInterrupt) else 3
    return 1 if result.failure else 0


def main(*, tracer: _jobs.Tracer | None = None) -> int:
    """Parses commands and translates expected errors into exit statuses.

    Args:
        tracer: Supplied trace and visualization engine for integration
            checks. The installed command uses the preview by default.

    Returns:
        Zero for success, 1 for execution, 2 for configuration, 3 for
        delivery failure or 130 for an interrupt.

    Raises:
        SystemExit: Help, version or invalid command syntax.
    """
    parser = _parser(is_standalone=tracer is _standalone.trace)
    argv = sys.argv[1:]
    split = argv.index("--") if "--" in argv else len(argv)
    if (
        argv
        and argv[0] in ("trace", "visualize", "breakpoints")
        and any(
            token.partition("=")[0] == "--heap-mib" for token in argv[:split]
        )
    ):
        replacements = "--compiler-heap-mib"
        if argv[0] != "breakpoints":
            replacements += " and --guest-heap-mib"
            if tracer is _standalone.trace:
                replacements += " and --worker-heap-mib"
        parser.error(f"--heap-mib is retired. Use {replacements}.")
    args = parser.parse_args(argv[:split])
    if not args.command:
        parser.print_help()
        return 0
    if args.command not in ("trace", "visualize") and split < len(argv):
        parser.error("Only trace and visualize accept guest arguments")
    if (
        args.command in ("trace", "visualize")
        and args.cache != "off"
        and args.cache_dir is None
    ):
        parser.error("Use --cache-dir with reuse or refresh")
    try:
        return _execute(args, argv[split + 1 :], tracer)
    except (OSError, ValueError, IndexError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130
