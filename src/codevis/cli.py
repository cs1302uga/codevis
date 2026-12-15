"""Run the internal trace preview and keep diagnostics off stdout."""

import argparse
import importlib.metadata
import os
import pathlib
import sys
import tempfile

import codevis_core as core
from codevis_core import native

import codevis
from codevis import _preview


def _parser() -> argparse.ArgumentParser:
    """Builds the command parser without configuring a JDK.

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
    trace = commands.add_parser(
        "trace",
        allow_abbrev=False,
        help="Run one trusted Java program.",
        description="Trace trusted Java sources with CODEVIS_PREVIEW_JAR. "
        "Pass guest arguments after --. This command runs unsandboxed code.",
    )
    trace.add_argument("files", nargs="+", type=pathlib.Path)
    trace.add_argument("--main-class")
    trace.add_argument("--source-root", type=pathlib.Path, action="append")
    trace.add_argument("--stdin", metavar="FILE", help="Use - to read stdin.")
    trace.add_argument("-o", "--output", default="-", help="Default: stdout.")
    trace.add_argument("--force", action="store_true")
    trace.add_argument(
        "--format", choices=("codevis", "modern"), default="codevis"
    )
    trace.add_argument("--allow-lossy", action="store_true")
    trace.add_argument("--cache", choices=("off",), default="off")
    defaults = codevis.TraceOptions()
    for key in (*_preview.LIMITS, "heap_mib"):
        trace.add_argument(
            "--" + key.replace("_", "-"),
            type=int,
            default=getattr(defaults, key),
            help="Default: %(default)s.",
        )
    for name in ("render", "visualize", "breakpoints", "list"):
        future = commands.add_parser(name, help="Not yet supported.")
        future.add_argument("inputs", nargs=argparse.REMAINDER)
    return parser


def _destination(args: argparse.Namespace) -> pathlib.Path | None:
    """Rejects known conflicts before launching the guest.

    Args:
        args: Parsed trace command.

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
            item.exists() and target.samefile(item) for item in inputs
        ):
            raise OSError(f"Refusing to overwrite input {target}")
    return target


def _write(data: bytes, target: pathlib.Path | None, force: bool) -> None:
    """Flushes stdout or publishes a staged file without partial replacement.

    Args:
        data: Complete JSON payload.
        target: File path or None for stdout.
        force: Allow replacing an existing destination.

    Raises:
        OSError: Delivery failed.
    """
    if target is None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return
    with tempfile.NamedTemporaryFile(
        dir=target.parent, delete_on_close=False
    ) as stage:
        stage.write(data)
        stage.close()
        if force:
            os.replace(stage.name, target)
        else:
            os.link(stage.name, target)


def _recover(data: bytes, target: pathlib.Path | None) -> None:
    """Attempts one private native save without rerunning a guest.

    Args:
        data: Validated native bytes.
        target: Requested file or None when writing to stdout.
    """
    folders = [None] if target is None else [target.parent, None]
    for folder in folders:
        try:
            with tempfile.NamedTemporaryFile(
                dir=folder,
                prefix="codevis-",
                suffix=".trace.json",
                delete=False,
            ) as recovery:
                try:
                    recovery.write(data)
                    recovery.close()
                except BaseException:
                    pathlib.Path(recovery.name).unlink(missing_ok=True)
                    raise
        except OSError as exc:
            print(f"Recovery failed: {exc}", file=sys.stderr)
            continue
        print(
            f"Recovered native trace at {recovery.name}. "
            "It may contain source and input.",
            file=sys.stderr,
        )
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
    for name in ("stdout", "stderr"):
        stream = getattr(trace, name)
        if stream.truncated:
            losses.append(f"{name} truncation")
        visible = trace.output(name, len(trace.steps)) if trace.steps else ""
        if trace.output(name) != visible:
            losses.append(f"final {name} after the last step")
    return losses


def _execute(args: argparse.Namespace, guest: list[str]) -> int:
    """Runs once and delivers a trace if the engine supplied one.

    Args:
        args: Parsed trace options.
        guest: Arguments following the separator, unchanged.

    Returns:
        Zero on success, one on execution failure or three on output failure.

    Raises:
        OSError: A required input could not be read.
        ValueError: Configuration or source selection failed.
        KeyboardInterrupt: Delivery stopped after attempting recovery.
    """
    try:
        target = _destination(args)
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 3
    stdin = ""
    if args.stdin is not None:
        stdin = (
            sys.stdin.buffer.read()
            if args.stdin == "-"
            else pathlib.Path(args.stdin).read_bytes()
        ).decode()
    roots = args.source_root or _preview.neighbor_roots(tuple(args.files))
    options = codevis.TraceOptions(
        source_roots=roots,
        **{key: getattr(args, key) for key in (*_preview.LIMITS, "heap_mib")},
    )
    job = codevis.Job.from_files(
        args.files,
        main_class=args.main_class,
        stdin=stdin,
        args=guest,
        options=options,
    )
    result = codevis.trace(job)
    print("codevis: fresh request (cache off)", file=sys.stderr)
    for message in result.diagnostics:
        print(message, file=sys.stderr)
    if result.failure:
        print(f"codevis: {result.failure}", file=sys.stderr)
    if result.trace is None:
        return 1
    data = native.dumps(result.trace)
    try:
        payload = data
        if args.format == "modern":
            losses = _losses(result.trace)
            if losses:
                print("Modern JSON loses " + ", ".join(losses), file=sys.stderr)
                if not args.allow_lossy:
                    raise OSError("Refusing lossy export without --allow-lossy")
            if result._modern is None:
                raise OSError("No original modern document is available")
            payload = result._modern
        _write(payload, target, args.force)
    except (OSError, KeyboardInterrupt) as exc:
        if isinstance(exc, BrokenPipeError):
            # Prevent interpreter shutdown from flushing the broken pipe again.
            with open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), sys.stdout.fileno())
        print(f"Trace delivery failed: {exc}", file=sys.stderr)
        _recover(data, target)
        if isinstance(exc, KeyboardInterrupt):
            raise
        return 3
    return 1 if result.failure else 0


def main() -> int:
    """Parses commands and translates expected errors into exit statuses.

    Returns:
        Zero for success, 1 for execution, 2 for configuration, 3 for
        delivery failure or 130 for an interrupt.

    Raises:
        SystemExit: Help, version or invalid command syntax.
    """
    parser = _parser()
    argv = sys.argv[1:]
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    if not args.command:
        parser.print_help()
        return 0
    if args.command != "trace":
        parser.error(f"{args.command} is not yet supported")
    try:
        return _execute(args, argv[split + 1 :])
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130
