"""Build version 1 Java result envelopes from recorded facts alone."""

import json
from collections.abc import Mapping
from typing import Any

from codevis_tracer_java import _model, _steps

_WIRE_BY_LIMIT = {
    "timeout_ms": "timeoutMillis",
    "max_snapshots": "snapshots",
    "max_output_bytes": "outputBytes",
    "max_heap_objects": "heapObjects",
    "max_elements": "elements",
    "max_trace_bytes": "traceBytes",
    "max_source_bytes": "sourceBytes",
    "max_source_files": "sourceFiles",
    "max_snapshot_bytes": "snapshotBytes",
    "max_frames": "frames",
    "max_threads": "threads",
}
_STREAM_COUNTS = {"stdoutBytes", "stderrBytes"}
_COUNTERS = _STREAM_COUNTS | {
    "snapshotsCaptured",
    "snapshotsRetained",
    "retainedBytes",
    "droppedSnapshots",
    "elapsedMillis",
}


def _keys(fields: Mapping, expected: set[str], name: str) -> None:
    """Requires exactly the named measurements, including unobserved ones.

    Args:
        fields: Submitted mapping.
        expected: Required keys.
        name: Mapping name for diagnostics.

    Raises:
        ValueError: Missing mapping or a mismatched key.
    """
    if fields is None or not isinstance(fields, Mapping):
        raise ValueError(name)
    differences = expected.symmetric_difference(fields)
    if differences:
        raise ValueError(f"Invalid {name} keys: {differences}")


def _limits(settings: Mapping[str, int | None]) -> dict[str, int]:
    """Translates resolved limits, spelling disabled budgets as zero.

    Args:
        settings: All eleven effective budgets.

    Returns:
        Budget amounts by wire name.

    Raises:
        ValueError: Missing, extra or invalid budget.
    """
    _keys(settings, set(_WIRE_BY_LIMIT), "limits")
    limits = {}
    for name, wire_name in _WIRE_BY_LIMIT.items():
        amount = settings[name]
        if amount is not None and (type(amount) is not int or amount <= 0):
            raise ValueError(name)
        limits[wire_name] = 0 if amount is None else amount
    return limits


def _counters(
    measurements: Mapping[str, int | None],
    step_count: int,
    exit_code: int | None,
) -> dict[str, int]:
    """Copies measured counts without re-encoding streams or timing export.

    Args:
        measurements: Counts stored during the job.
        step_count: Number of retained steps.
        exit_code: Observed process exit status, if available.

    Returns:
        Counters with unobserved measurements omitted.

    Raises:
        ValueError: Missing, conflicting or invalid measurement.
    """
    _keys(measurements, _COUNTERS, "counters")
    counters = {}
    for name, count in measurements.items():
        if count is None and name in _STREAM_COUNTS:
            continue
        if type(count) is not int or count < 0:
            raise ValueError(name)
        counters[name] = count
    if counters["snapshotsRetained"] != step_count:
        raise ValueError("snapshotsRetained")
    if counters["snapshotsCaptured"] < step_count or (
        not step_count and counters["snapshotsCaptured"]
    ):
        raise ValueError("snapshotsCaptured")
    if bool(counters["retainedBytes"]) != bool(step_count):
        raise ValueError("retainedBytes")
    if exit_code is not None:
        if type(exit_code) is not int:
            raise ValueError("guest_exit_code")
        counters["guestExitCode"] = exit_code
    return counters


def _strings(parts: tuple[str, ...] | None, name: str) -> tuple[str, ...]:
    """Checks a sequence of text fields before encoding.

    Args:
        parts: Ordered strings.
        name: Field name for diagnostics.

    Returns:
        The unchanged strings.

    Raises:
        ValueError: The field is absent or contains non-text entries.
    """
    if not isinstance(parts, tuple) or not all(
        isinstance(part, str) for part in parts
    ):
        raise ValueError(name)
    return parts


def _stream(stream: _model.Stream, name: str) -> str:
    """Combines retained chunks without adding separators.

    Args:
        stream: Text chunks and truncation flag.
        name: Stream name for diagnostics.

    Returns:
        Retained output including chunks after the last stop.

    Raises:
        ValueError: The stream shape or a chunk is invalid.
    """
    if (
        not isinstance(stream, tuple)
        or len(stream) != 2
        or type(stream[1]) is not bool
    ):
        raise ValueError(name)
    return "".join(_strings(stream[0], name))


def _payload(
    context: _model.Context,
    capture: _model.Capture,
    format_name: str,
    *,
    should_inline_strings: bool,
) -> dict[str, Any]:
    """Builds the source header and preserves the recorded sequence.

    Args:
        context: Source and input metadata for this recording.
        capture: Recording to export.
        format_name: Either modern or pytutor.
        should_inline_strings: Whether Python Tutor slots show string text.

    Returns:
        A trace payload with the requested format's sequence field.

    Raises:
        ValueError: Required metadata is missing or export is unsupported.
    """
    if type(capture.multithread) is not bool:
        raise ValueError("multithread")
    if capture.multithread and format_name == "pytutor":
        raise ValueError("pytutor cannot represent multithread recordings")
    if capture.steps is None or not isinstance(capture.steps, tuple):
        raise ValueError("steps")
    if context.uncaptured_output is not None:
        raise ValueError("uncaptured_output conflicts with capture")
    if type(context.stdin) is not str:
        raise ValueError("stdin")
    for name in ("code", "entry_file"):
        if type(getattr(context, name)) is not str:
            raise ValueError(name)
    sources = context.sources
    if not isinstance(sources, Mapping) or not all(
        isinstance(path, str) and isinstance(text, str)
        for path, text in sources.items()
    ):
        raise ValueError("sources")
    if context.entry_file not in sources:
        raise ValueError("entry_file missing from sources")
    payload: dict[str, Any] = {
        "code": context.code,
        "stdin": context.stdin,
        "args": context.args,
        "sources": dict(sources),
        "entryFile": context.entry_file,
    }
    try:
        steps = _steps.sequence(
            capture,
            context.stdin,
            is_modern=format_name == "modern",
            should_inline_strings=should_inline_strings,
        )
    except AttributeError as error:
        raise ValueError(f"steps missing field: {error.name}") from error
    if format_name == "modern":
        payload.update(format="modern", steps=steps, breakpoints=None)
    else:
        payload.update(userlog="", trace=steps)
    return payload


def _document(
    result: _model.Result, format_name: str, *, should_inline_strings: bool
) -> dict[str, Any]:
    """Collects original job facts and one optional recording.

    Args:
        result: Recorded disposition and job context.
        format_name: Requested output format.
        should_inline_strings: Whether Python Tutor slots show string text.

    Returns:
        The shared version 1 document.

    Raises:
        ValueError: Required fields are inconsistent or invalid.
        AttributeError: A structural input lacks a required attribute.
    """
    if format_name not in ("modern", "pytutor"):
        raise ValueError("format")
    context = result.context
    if context is None:
        raise ValueError("context")
    if result.status not in ("completed", "failed", "stopped", "cancelled"):
        raise ValueError("status")
    if result.phase not in ("source", "compile", "trace"):
        raise ValueError("phase")
    complete = result.status == "completed"
    if complete != (result.reason is None) or (
        not complete
        and (not isinstance(result.reason, str) or not result.reason)
    ):
        raise ValueError("reason")
    if (result.status == "cancelled") != (result.reason == "cancelled"):
        raise ValueError("cancelled status and reason disagree")
    path_error = context.class_path_error
    if result.reason == "class_path_error":
        if (
            path_error is None
            or result.status != "failed"
            or result.phase != "compile"
        ):
            raise ValueError("class_path_error")
        _keys(path_error, {"entry", "path", "reason"}, "class_path_error")
        if not all(isinstance(text, str) for text in path_error.values()):
            raise ValueError("class_path_error")
    elif path_error is not None:
        raise ValueError("unexpected class_path_error")
    capture = result.capture
    if capture is None:
        for name in ("code", "stdin", "sources", "entry_file"):
            if getattr(context, name) is not None:
                raise ValueError(f"{name} without capture")
        outputs = _strings(context.uncaptured_output, "uncaptured_output")
        if len(outputs) != 2:
            raise ValueError("uncaptured_output")
        stdout, stderr = outputs
        payload = None
    else:
        stdout = _stream(capture.stdout, "stdout")
        stderr = _stream(capture.stderr, "stderr")
        payload = _payload(
            context,
            capture,
            format_name,
            should_inline_strings=should_inline_strings,
        )
        if result.phase != "trace":
            raise ValueError("capture outside trace phase")
        if capture.completeness not in ("complete", "incomplete", "unknown"):
            raise ValueError("capture completeness")
        if complete != (capture.completeness == "complete"):
            raise ValueError("capture completeness conflicts with status")
        if (complete and capture.stop_reason is not None) or (
            (result.status == "cancelled")
            != (capture.stop_reason == "cancelled")
        ):
            raise ValueError("capture stop_reason conflicts with status")
    counters = _counters(
        context.counters,
        len(capture.steps) if capture is not None else 0,
        getattr(result, "guest_exit_code", None),
    )
    if stdout and counters.get("stdoutBytes") == 0:
        raise ValueError("stdoutBytes conflicts with stdout")
    if stderr and counters.get("stderrBytes") == 0:
        raise ValueError("stderrBytes conflicts with stderr")
    if result.phase != "trace":
        if complete:
            raise ValueError("completed job outside trace phase")
        if stdout or stderr or _STREAM_COUNTS.intersection(counters):
            raise ValueError("guest streams outside trace phase")
        if "guestExitCode" in counters:
            raise ValueError("guest_exit_code outside trace phase")
        if counters["elapsedMillis"] or counters["droppedSnapshots"]:
            raise ValueError("trace counters outside trace phase")
    elif complete:
        if capture is None:
            raise ValueError("completed job without capture")
        if counters.get("guestExitCode", 0) != 0:
            raise ValueError("guest_exit_code conflicts with completion")
    return {
        "schemaVersion": 1,
        "format": format_name,
        "status": "stopped" if result.status == "cancelled" else result.status,
        "stopReason": result.reason,
        "phase": result.phase,
        "complete": complete,
        "trace": payload,
        "limits": _limits(context.limits),
        "args": _strings(context.args, "args"),
        "counters": counters,
        "diagnostics": _strings(result.diagnostics, "diagnostics"),
        "stdout": stdout,
        "stderr": stderr,
        "classPathError": dict(path_error) if path_error is not None else None,
    }


def envelope(
    result: _model.Result,
    *,
    format_name: str,
    should_inline_strings: bool = False,
) -> bytes:
    """Serializes a version 1 result without launching a guest.

    Args:
        result: Job result or a structurally compatible record.
        format_name: Either modern or pytutor.
        should_inline_strings: Show string text in Python Tutor slots, losing
            visible string identity. Modern output always keeps references.

    Returns:
        Complete UTF-8 JSON bytes for the supported recording.

    Raises:
        ValueError: Required evidence is missing, invalid or unsupported.
    """
    if type(should_inline_strings) is not bool:
        raise ValueError("should_inline_strings")
    try:
        document = _document(
            result, format_name, should_inline_strings=should_inline_strings
        )
    except AttributeError as error:
        raise ValueError(f"Missing field: {error.name}") from error
    return json.dumps(document, allow_nan=False).encode("utf-8")
