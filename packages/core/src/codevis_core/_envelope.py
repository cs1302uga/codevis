"""Reads the job evidence surrounding a single-stack modern Java trace."""

import dataclasses
from typing import Any, Literal

from codevis_core import _json, _modern, capture, snapshots

type _Record = dict[str, Any]
type _Stop = Literal["deadline", "limit", "cancelled", "tracer_failure"]
_LIMITS = (
    "timeoutMillis",
    "snapshots",
    "outputBytes",
    "heapObjects",
    "elements",
    "traceBytes",
    "sourceBytes",
    "sourceFiles",
    "snapshotBytes",
    "frames",
    "threads",
)


def _termination(
    doc: _Record, exit_code: int | None
) -> tuple[_Stop | None, capture.GuestOutcome]:
    """Separates tracing interruptions from observed guest failures.

    Args:
        doc: Modern job with a recording.
        exit_code: Process status when measured.

    Returns:
        The capture stop reason and guest termination evidence.

    Raises:
        KeyError: Missing job status or completion evidence.
        ValueError: Contradictory status, stop reason or exit code.
    """
    status = doc["status"]
    reason = doc["stopReason"]
    if doc["complete"] is not (status == "completed"):
        raise ValueError("Modern complete flag conflicts with status")
    if status == "completed" and reason is None:
        return None, capture.GuestOutcome("success", exit_code=exit_code)
    if status == "failed":
        if reason == "guest_exception":
            return None, capture.GuestOutcome(
                "uncaught_exception", exit_code=exit_code
            )
        if reason == "guest_exit" and exit_code != 0:
            return None, capture.GuestOutcome(exit_code=exit_code)
        if reason == "tracer_error":
            return "tracer_failure", capture.GuestOutcome()
    if status == "stopped":
        # A launcher code during interruption may describe forced cleanup.
        if reason == "cancelled":
            return "cancelled", capture.GuestOutcome()
        if reason == "timeout":
            return "deadline", capture.GuestOutcome()
        if reason in (
            "snapshot_limit",
            "snapshot_byte_limit",
            "trace_limit",
            "output_limit",
            "thread_limit",
            "frame_limit",
            "heap_limit",
            "element_limit",
        ):
            return "limit", capture.GuestOutcome()
    raise ValueError("Invalid modern status or stopReason")


def _measurements(doc: _Record, step_count: int) -> str | None:
    """Checks retained counts and identifies a truncated output stream.

    Args:
        doc: Job with per-stream byte counts when measured.
        step_count: Number of retained observations.

    Returns:
        The uniquely identified truncated stream, if any.

    Raises:
        KeyError: A required counter or budget is missing.
        TypeError: Measurements are not JSON objects.
        ValueError: Invalid counts or ambiguous truncation.
    """
    limits = _json.record(doc["limits"])
    counters = _json.record(doc["counters"])
    for name in _LIMITS:
        if type(limits[name]) is not int or limits[name] < 0:
            raise ValueError(f"Invalid modern limit {name}")
    for name, count in counters.items():
        if type(count) is not int or (name != "guestExitCode" and count < 0):
            raise ValueError(f"Invalid modern counter {name}")
    if not {"elapsedMillis", "droppedSnapshots"} <= counters.keys():
        raise ValueError("Missing modern trace counters")
    if counters["snapshotsRetained"] != step_count:
        raise ValueError("Inconsistent snapshotsRetained")
    if counters["snapshotsCaptured"] < step_count or (
        not step_count and counters["snapshotsCaptured"]
    ):
        raise ValueError("Inconsistent snapshotsCaptured")
    if bool(counters["retainedBytes"]) != bool(step_count):
        raise ValueError("Inconsistent retainedBytes")
    limit_bytes = limits["outputBytes"]
    candidates = []
    for stream in ("stdout", "stderr"):
        count_bytes = counters.get(stream + "Bytes")
        if count_bytes == 0 and doc[stream]:
            raise ValueError(f"Invalid {stream}Bytes")
        if limit_bytes and count_bytes is not None:
            if count_bytes > limit_bytes:
                raise ValueError(f"Excess {stream}Bytes")
            if count_bytes == limit_bytes:
                candidates.append(stream)
    if doc["stopReason"] != "output_limit":
        return None
    if (
        len(candidates) != 1
        or not {"stdoutBytes", "stderrBytes"} <= counters.keys()
    ):
        raise ValueError("Cannot identify the truncated output stream")
    return candidates[0]


def _stream(
    doc: _Record,
    name: str,
    observed: capture.OutputStream,
    truncated: str | None,
) -> capture.OutputStream:
    """Extends a visible prefix with output written after the last stop.

    Args:
        doc: Job with final streams.
        name: Stream name.
        observed: Changes already visible at retained steps.
        truncated: Name of the stream cut short, if known.

    Returns:
        Final output with the same chunk positions for all earlier steps.

    Raises:
        KeyError: The final stream is missing.
        ValueError: The final stream contradicts its visible prefix.
    """
    final = doc[name]
    prefix = "".join(observed.chunks)
    if not isinstance(final, str) or not final.startswith(prefix):
        raise ValueError(f"Invalid final {name}")
    suffix = final[len(prefix) :]
    chunks = observed.chunks + (suffix,) if suffix else observed.chunks
    return capture.OutputStream(chunks, truncated == name)


def read(doc: _Record) -> snapshots.Trace:
    """Reads one modern v1 result without executing or importing a tracer.

    Args:
        doc: Parsed modern envelope.

    Returns:
        A trace carrying the job's completion and termination evidence.

    Raises:
        KeyError: A required field is missing.
        TypeError: A container has the wrong type.
        ValueError: Missing recording, conflicting or unsupported evidence.
    """
    version = doc["schemaVersion"]
    if type(version) is not int or version != 1 or doc["format"] != "modern":
        raise ValueError("Unsupported modern envelope version or format")
    if doc["trace"] is None:
        raise ValueError("Modern Java result has no recording")
    payload = _json.record(doc["trace"])
    if payload.get("format", "modern") != "modern" or payload.keys() & {
        "trace",
        "schemaVersion",
        "version",
        "required_features",
        "streams",
        "capture",
        "guest_outcome",
    }:
        raise ValueError("Conflicting modern trace layouts")
    if payload.get("breakpoints") is not None:
        raise ValueError("Unexpected breakpoints in modern result")
    if (
        doc["phase"] not in ("trace", "serialize")
        or doc["classPathError"] is not None
    ):
        raise ValueError("Invalid phase or classPathError for a recording")
    for name in ("args", "diagnostics"):
        if not all(isinstance(text, str) for text in _json.array(doc[name])):
            raise ValueError(f"Invalid modern {name}")
    if payload.get("args", doc["args"]) != doc["args"]:
        raise ValueError("Conflicting modern args")
    steps = _json.array(payload["steps"])
    truncated = _measurements(doc, len(steps))
    stop, outcome = _termination(doc, doc["counters"].get("guestExitCode"))
    has_causes = False
    for position, step in enumerate(steps, 1):
        row = _json.record(step)
        if "step" in row and row["step"] != position:
            raise ValueError("Invalid retained step number")
        if "stdout" not in row or "stderr" not in row:
            raise ValueError("Missing stdout or stderr prefix")
        has_causes |= "cause" in row
    trace = _modern.read(payload, has_causes=has_causes)
    provenance = {
        **trace.provenance,
        "phase": doc["phase"],
        "status": doc["status"],
    }
    if doc["stopReason"] is not None:
        provenance["stopReason"] = doc["stopReason"]
    return dataclasses.replace(
        trace,
        stdout=_stream(doc, "stdout", trace.stdout, truncated),
        stderr=_stream(doc, "stderr", trace.stderr, truncated),
        completeness="complete" if doc["complete"] else "incomplete",
        stop_reason=stop,
        guest_outcome=outcome,
        provenance=provenance,
    )
