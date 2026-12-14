"""One-shot Java modern-trace execution and breakpoint discovery."""

import json
import math
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pycodevis import errors, model
from pycodevis.tracing import _cache, _env, _provision, _sources


@dataclass(frozen=True)
class BreakpointInfo:
    """Single executable breakpoint location reported by ``code-tracer.jar``.

    Attributes:
        line: 1-based executable source line number.
        file: Optional relative source filename when provided.
        method: Optional enclosing method name when provided.
    """

    line: int
    file: str | None = None
    method: str | None = None


def validate_timeout_secs(timeout_secs: float | None) -> int | None:
    """Validate ``timeout_secs`` and convert to positive milliseconds.

    Args:
        timeout_secs: Timeout in seconds (finite and ``> 0``), or ``None`` for
            unlimited execution.

    Returns:
        Timeout in milliseconds (at least ``1``), or ``None`` when unlimited.

    Raises:
        ValueError: If ``timeout_secs`` is not finite or ``<= 0``.
    """
    if timeout_secs is None:
        return None
    if not math.isfinite(timeout_secs) or timeout_secs <= 0.0:
        raise ValueError(
            f"timeout_secs must be finite and positive; got {timeout_secs!r}."
        )
    return max(1, round(timeout_secs * 1000.0))


def _raise_from_envelope(
    envelope: dict[str, Any],
    *,
    returncode: int | None,
    fallback_stderr: str,
) -> None:
    """Raise ``TraceError`` for any non-completed tracer result envelope.

    Args:
        envelope: Parsed tracer result envelope dictionary.
        returncode: Process exit code, or ``None``.
        fallback_stderr: Subprocess stderr used when envelope stderr is empty.

    Raises:
        TraceError: Always raised with ``batch_result`` and ``partial_trace``.
    """
    status = str(envelope.get("status", "failed"))
    stop_reason = envelope.get("stopReason")
    diagnostics = envelope.get("diagnostics")
    diag_summary = ""
    if isinstance(diagnostics, list) and diagnostics:
        diag_summary = "; ".join(str(item) for item in diagnostics[:3])
    reason = f" ({stop_reason})" if stop_reason else ""
    detail = f": {diag_summary}" if diag_summary else ""
    raw_trace = envelope.get("trace")
    partial = raw_trace if isinstance(raw_trace, dict) else None
    raise errors.TraceError(
        f"Java trace {status}{reason}{detail}",
        stdout=str(envelope.get("stdout", "")),
        stderr=str(envelope.get("stderr", "") or fallback_stderr),
        returncode=returncode,
        batch_result=envelope,
        partial_trace=partial,
    )


def trace_java_raw(
    source: _sources.JavaSource,
    *,
    toolchain: _provision.Toolchain | None = None,
    cache: _cache.TraceCache | None = None,
    breakpoints: Sequence[model.BreakpointLike] | None = None,
    all_breakpoints: bool = False,
    accumulate_breakpoints: bool = False,
    class_path: Sequence[Path | str] = (),
    stdin: str | None = None,
    stdin_file: Path | None = None,
    type_style: Literal["simple", "fqn"] = "simple",
    remove_main_args: bool = True,
    remove_method_this: bool = False,
    eval_enum_hash: bool = True,
    max_snapshots: int = 1000,
    inspection: Literal["TRUSTED", "FIELDS"] = "TRUSTED",
    timeout_secs: float | None = 30.0,
) -> dict[str, Any]:
    """Run one-shot ``code-tracer.jar trace --format=modern --result-envelope``.

    Fails closed on any non-completed tracer result (including
    ``guest_exception``) by raising ``TraceError`` with ``.batch_result`` and
    ``.partial_trace`` populated.

    Args:
        source: Java source string, single ``Path``, filename-to-source
            ``Mapping``, or non-empty ``Sequence[Path]``.
        toolchain: Optional pre-provisioned ``Toolchain``.
        cache: Optional ``TraceCache`` checked and populated on success.
        breakpoints: Optional sequence of ``int`` or ``str`` breakpoint specs
            (e.g. ``5``, ``"Helper.java:5"``, ``"pkg/Helper.java:5"``).
        all_breakpoints: Capture every reached executable breakpoint in order.
        accumulate_breakpoints: Accumulate repeated hits per breakpoint line.
        class_path: Optional classpath entries forwarded via ``--class-path``.
        stdin: Optional inline guest standard input string.
        stdin_file: Optional file path supplied as guest standard input.
        type_style: Type name style (``"simple"`` or ``"fqn"``).
        remove_main_args: Omit ``args`` parameter from ``main``.
        remove_method_this: Omit ``this`` receiver metadata from frames.
        eval_enum_hash: Eagerly evaluate lazy enum hash codes.
        max_snapshots: Snapshot limit passed to ``--max-snapshots``.
        inspection: Tracer inspection policy (``"TRUSTED"`` or ``"FIELDS"``).
        timeout_secs: Timeout in seconds (finite ``> 0``), or ``None`` for
            unlimited execution.

    Returns:
        Lossless raw modern trace JSON dictionary unwrapped from the envelope.

    Raises:
        ValueError: If both ``stdin`` and ``stdin_file`` are supplied or if
            ``timeout_secs`` is invalid.
        ValidationError: If ``source`` or any breakpoint spec is invalid.
        TraceError: If tracing fails, times out, matches zero requested
            breakpoints, or terminates with a guest exception or budget stop.
    """
    if stdin is not None and stdin_file is not None:
        raise ValueError("Cannot specify both stdin and stdin_file.")
    timeout_ms = validate_timeout_secs(timeout_secs)
    source_str = _sources.coerce_java_source(source)
    normalized_bps: tuple[str, ...] | None = (
        model.normalize_breakpoints(breakpoints)
        if breakpoints is not None
        else None
    )
    resolved_tc = (
        toolchain if toolchain is not None else _provision.ensure_toolchain()
    )

    def _execute() -> dict[str, Any]:
        cli_args: list[str] = [
            "trace",
            "--format=modern",
            "--result-envelope",
            f"--type-style={type_style}",
            f"--inspection={inspection}",
            f"--max-snapshots={max_snapshots}",
        ]
        if timeout_ms is not None:
            cli_args.append(f"--timeout-ms={timeout_ms}")
        if all_breakpoints:
            cli_args.append("--all-breakpoints")
        if normalized_bps is not None:
            for spec in normalized_bps:
                cli_args.extend(["-b", spec])
        if accumulate_breakpoints:
            cli_args.append("--accumulate-breakpoints")
        if remove_main_args:
            cli_args.append("--remove-main-args")
        if remove_method_this:
            cli_args.append("--remove-method-this")
        if not eval_enum_hash:
            cli_args.append("--no-eval-enum-hash")
        for cp_entry in class_path:
            cli_args.append(f"--class-path={cp_entry}")
        if stdin is not None:
            cli_args.extend(["--stdin", stdin])
        if stdin_file is not None:
            cli_args.extend(["--stdin-file", str(stdin_file)])

        java_exe = _env.jdk_executable(resolved_tc.jdk_home, "java")
        cmd = [
            str(java_exe),
            "-Djava.awt.headless=true",
            "--enable-native-access=ALL-UNNAMED",
            "-jar",
            str(resolved_tc.tracer_jar),
            *cli_args,
        ]
        proc_timeout = timeout_secs + 15.0 if timeout_secs is not None else None
        try:
            proc = subprocess.run(
                cmd,
                input=source_str,
                capture_output=True,
                text=True,
                timeout=proc_timeout,
                check=False,
                env=_env.sanitize_java_env(
                    selected_java_home=resolved_tc.jdk_home
                ),
            )
        except subprocess.TimeoutExpired as exc:
            raise errors.TraceError(
                f"Java trace timed out after {timeout_secs}s.",
                stdout=str(exc.stdout or ""),
                stderr=str(exc.stderr or ""),
                returncode=None,
            ) from exc
        except OSError as exc:
            raise errors.TraceError(
                f"Failed to launch Java tracer: {exc}",
            ) from exc

        envelope: dict[str, Any] | None = None
        if proc.stdout.strip():
            try:
                parsed = json.loads(proc.stdout)
                if isinstance(parsed, dict):
                    envelope = parsed
            except ValueError:
                envelope = None

        if envelope is None:
            raise errors.TraceError(
                f"Tracer exited with code {proc.returncode} without a JSON "
                f"result envelope.",
                stdout=proc.stdout,
                stderr=proc.stderr,
                returncode=proc.returncode,
            )

        if proc.returncode != 0 or envelope.get("status") != "completed":
            _raise_from_envelope(
                envelope,
                returncode=proc.returncode,
                fallback_stderr=proc.stderr,
            )

        trace_obj = envelope.get("trace")
        if not isinstance(trace_obj, dict):
            raise errors.TraceError(
                "Completed trace envelope contained no trace object.",
                stdout=str(envelope.get("stdout", "")),
                stderr=str(envelope.get("stderr", "") or proc.stderr),
                returncode=proc.returncode,
                batch_result=envelope,
            )
        if (
            normalized_bps
            and isinstance(trace_obj.get("steps"), list)
            and len(trace_obj["steps"]) == 0
        ):
            raw_sources = trace_obj.get("sources")
            avail = ""
            if isinstance(raw_sources, dict) and raw_sources:
                avail = f" (available sources: {sorted(raw_sources)})"
            raise errors.TraceError(
                f"No execution steps matched breakpoints "
                f"{list(normalized_bps)}{avail}.",
                stdout=str(envelope.get("stdout", "")),
                stderr=str(envelope.get("stderr", "") or proc.stderr),
                returncode=proc.returncode,
                batch_result=envelope,
                partial_trace=trace_obj,
            )
        return trace_obj

    if cache is None:
        return _execute()

    cache_key = _cache.build_trace_cache_key(
        source=source_str,
        toolchain=resolved_tc,
        breakpoints=normalized_bps,
        all_breakpoints=all_breakpoints,
        accumulate_breakpoints=accumulate_breakpoints,
        class_path=class_path,
        stdin=stdin,
        stdin_file=stdin_file,
        type_style=type_style,
        remove_main_args=remove_main_args,
        remove_method_this=remove_method_this,
        eval_enum_hash=eval_enum_hash,
        max_snapshots=max_snapshots,
        inspection=inspection,
    )
    return cache.get_or_compute(cache_key, _execute)


def list_breakpoints(
    source: _sources.JavaSource,
    *,
    toolchain: _provision.Toolchain | None = None,
    class_path: Sequence[Path | str] = (),
    timeout_secs: float | None = 30.0,
) -> tuple[BreakpointInfo, ...]:
    """List executable breakpoint lines for ``source`` via ``code-tracer.jar``.

    Args:
        source: Java source string, single ``Path``, filename-to-source
            ``Mapping``, or non-empty ``Sequence[Path]``.
        toolchain: Optional pre-provisioned ``Toolchain``.
        class_path: Optional classpath entries forwarded via ``--class-path``.
        timeout_secs: Subprocess timeout in seconds, or ``None`` for unlimited.

    Returns:
        Tuple of ``BreakpointInfo`` entries in tracer order.

    Raises:
        ValueError: If ``timeout_secs`` is invalid.
        ValidationError: If ``source`` is invalid.
        TraceError: If breakpoint discovery fails or times out.
    """
    validate_timeout_secs(timeout_secs)
    source_str = _sources.coerce_java_source(source)
    resolved_tc = (
        toolchain if toolchain is not None else _provision.ensure_toolchain()
    )
    java_exe = _env.jdk_executable(resolved_tc.jdk_home, "java")
    cmd = [
        str(java_exe),
        "-Djava.awt.headless=true",
        "--enable-native-access=ALL-UNNAMED",
        "-jar",
        str(resolved_tc.tracer_jar),
        "list-breakpoints",
        "--json",
    ]
    for cp_entry in class_path:
        cmd.append(f"--class-path={cp_entry}")

    try:
        proc = subprocess.run(
            cmd,
            input=source_str,
            capture_output=True,
            text=True,
            timeout=timeout_secs,
            check=False,
            env=_env.sanitize_java_env(selected_java_home=resolved_tc.jdk_home),
        )
    except subprocess.TimeoutExpired as exc:
        raise errors.TraceError(
            f"list-breakpoints timed out after {timeout_secs}s.",
            stdout=str(exc.stdout or ""),
            stderr=str(exc.stderr or ""),
            returncode=None,
        ) from exc
    except OSError as exc:
        raise errors.TraceError(
            f"Failed to launch list-breakpoints: {exc}"
        ) from exc

    if proc.returncode != 0:
        raise errors.TraceError(
            f"list-breakpoints failed with exit code {proc.returncode}.",
            stdout=proc.stdout,
            stderr=proc.stderr,
            returncode=proc.returncode,
        )

    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        raise errors.TraceError(
            f"Malformed JSON from list-breakpoints: {exc}",
            stdout=proc.stdout,
            stderr=proc.stderr,
            returncode=proc.returncode,
        ) from exc

    entries: list[BreakpointInfo] = []
    raw_items: list[Any] = []
    if isinstance(data, list):
        raw_items = data
    elif isinstance(data, dict) and isinstance(data.get("breakpoints"), list):
        raw_items = data["breakpoints"]

    for item in raw_items:
        if isinstance(item, int):
            entries.append(BreakpointInfo(line=item))
            continue
        if not isinstance(item, dict):
            continue
        if item.get("validBreakpoint") is False:
            continue
        line_val = item.get("lineNumber", item.get("line"))
        if isinstance(line_val, int):
            entries.append(
                BreakpointInfo(
                    line=line_val,
                    file=(
                        str(item["file"])
                        if item.get("file") is not None
                        else None
                    ),
                    method=(
                        str(item["method"])
                        if item.get("method") is not None
                        else None
                    ),
                )
            )
    return tuple(entries)
