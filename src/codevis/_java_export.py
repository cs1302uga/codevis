"""Save and export native Java observations with their original job facts."""

import copy
import dataclasses
import hashlib
import os
import pathlib
import tempfile
from collections.abc import Mapping
from typing import cast

import codevis_core as core
import codevis_tracer_java as tracer
from codevis_core import java, native


@dataclasses.dataclass(frozen=True, slots=True, repr=False)
class JavaTraceReceipt:
    """Connects one native save to the job facts absent from the file.

    Keep the receipt returned by save_java_trace for export_java. It
    contains source and input, but no recording or open file handle.
    """

    _identity: os.stat_result
    _digest: bytes
    _facts: tracer.Result


def save_java_trace(
    result: tracer.Result, path: str | pathlib.Path
) -> JavaTraceReceipt:
    """Creates a native file and retains this job's separate envelope facts.

    Args:
        result: Original standalone Java job, including interrupted captures.
        path: New native file. An existing destination is never replaced.

    Returns:
        An in-memory receipt for exporting this particular save.

    Raises:
        ExportError: No recording exists or the save cannot be identified.
        ValueError: The recording is inconsistent.
        TypeError: The result contains invalid observations.
        OSError: The file cannot be created or written.
    """
    trace = java.adapt(cast(java.Result, result)).trace
    if trace is None:
        raise tracer.ExportError("No Java capture to save")
    encoded = native.dumps(trace)
    facts = copy.deepcopy(result._replace(capture=None))
    destination = pathlib.Path(path)
    with tempfile.NamedTemporaryFile(
        dir=destination.parent, delete_on_close=False
    ) as stage:
        stage.write(encoded)
        stage.close()
        # Windows finalizes the modification time on closing the writer.
        with open(stage.name, "rb") as saved:
            identity = os.fstat(saved.fileno())
        if not identity.st_ino:
            raise tracer.ExportError("Cannot identify the original Java save")
        receipt = JavaTraceReceipt(
            identity, hashlib.sha256(encoded).digest(), facts
        )
        os.link(stage.name, destination)
    return receipt


def _slot(observed: core.Value) -> tuple:
    """Converts one observed slot without following object references.

    Args:
        observed: A Java value in a native snapshot.

    Returns:
        The corresponding tagged slot with the original reference or bits.

    Raises:
        ExportError: The slot cannot occur in a Java recording.
    """
    match observed:
        case core.Reference(target):
            return ("ref", target)
        case core.UncertainReference(handle):
            return ("uncertain", handle)
        case java.Primitive(name, payload):
            return ("primitive", name, payload)
        case java.Null(name):
            return ("null", name)
        case core.Omitted(reason):
            return ("omitted", reason)
        case core.Unavailable():
            return ("unavailable",)
        case _:
            raise tracer.ExportError("Expected a Java slot")


def _bindings(
    bindings: Mapping[str, core.Value],
    declarations: Mapping[str, java.Declaration],
) -> dict[str, tuple]:
    """Restores declaration metadata independently of runtime object types.

    Args:
        bindings: Local, static or object slots in observation order.
        declarations: Recorded Java types and modifiers by name.

    Returns:
        Writer bindings, leaving undeclared slots such as this unwrapped.
    """
    slots_by_name = {}
    for name, observed in bindings.items():
        slot = _slot(observed)
        declaration = declarations.get(name)
        if declaration is not None:
            slot = ("declared", declaration.type_name, declaration.final, slot)
        slots_by_name[name] = slot
    return slots_by_name


def _state(record: core.ObjectState) -> tuple:
    """Restores one heap record, preserving order, aliases and omissions.

    Args:
        record: One object's state in the reloaded snapshot.

    Returns:
        A tagged Java object record for the writer.

    Raises:
        ExportError: The object is not a supported Java state.
    """
    name = record.type_name
    contents = record.contents
    if record.lambda_method is not None:
        fields = (
            _bindings(contents, record.declarations)
            if isinstance(contents, Mapping)
            else None
        )
        return ("lambda", name, record.lambda_method.sam, fields)
    match contents:
        case Mapping():
            return ("fields", name, _bindings(contents, record.declarations))
        case tuple():
            return ("array", name, tuple(map(_slot, contents)))
        case java.Set(elements):
            return ("set", name, tuple(map(_slot, elements)))
        case java.Map(entries):
            pairs = tuple((_slot(k), _slot(v)) for k, v in entries)
            return ("map", name, pairs)
        case java.String(text):
            return ("string", name, text)
        case java.Primitive(_, payload):
            return ("box", name, payload)
        case core.Omitted(reason):
            return ("omitted", name, reason)
        case core.Unavailable():
            return ("unavailable", name)
        case _:
            raise tracer.ExportError("Expected a Java heap record")


def _step(snapshot: core.Snapshot) -> tracer.Step:
    """Reads the stacks, heap and output boundaries at a retained stop.

    Args:
        snapshot: Native observation with its event cause.

    Returns:
        One Java writer step in the same thread and invocation order.

    Raises:
        ExportError: A Java frame lacks its source path.
    """
    stacks = []
    details_by_id: dict[str, tuple[str, str]] = {}
    for thread in snapshot.threads:
        if thread.name is not None and thread.state is not None:
            details_by_id[thread.id] = (thread.name, thread.state)
        calls = []
        for frame in thread.frames:
            if frame.file is None:
                raise tracer.ExportError("Missing Java frame source path")
            calls.append(
                (
                    frame.id,
                    frame.method,
                    _bindings(frame.locals, frame.declarations),
                    frame.file,
                    frame.line,
                )
            )
        stacks.append((thread.id, tuple(calls)))
    cursor = snapshot.input
    return tracer.Step(
        threads=tuple(stacks),
        objects={key: _state(state) for key, state in snapshot.objects.items()},
        statics=_bindings(snapshot.statics, snapshot.declarations),
        input=(cursor.kind, cursor.position, cursor.unit),
        visible_chunks=(snapshot.stdout_chunks, snapshot.stderr_chunks),
        cause=snapshot.cause,
        triggering_thread_id=snapshot.triggering_thread_id,
        thread_details=details_by_id or None,
    )


def unknown_thread_cause(trace: core.Trace) -> str | None:
    """Identifies the first event a modern multithread export cannot label.

    Args:
        trace: Native recording from a saved file or cache hit.

    Returns:
        A diagnostic with the one-based step position, or None for a
        single-stack recording or a recording with all causes known.
    """
    if trace.multithread:
        for position, step in enumerate(trace.steps, 1):
            if step.cause == ("unknown",):
                return f"unknown cause at step {position}"
    return None


def export_java(
    path: str | pathlib.Path,
    *,
    format: str,  # noqa: A002 - matches the standalone writer
    receipt: JavaTraceReceipt | None = None,
) -> bytes:
    """Reloads a native Java file and returns a complete v1 display envelope.

    Args:
        path: The unmodified native save.
        format: Either "modern" or "pytutor".
        receipt: The original save's job facts. A file alone lacks these.

    Returns:
        UTF-8 JSON bytes without executing Java or writing any files.

    Raises:
        ExportError: The format, job evidence or recording cannot
            support this export.
        OSError: Reading the input failed.
        ValueError: The native file is invalid or unsupported.
    """
    if format not in ("modern", "pytutor"):
        raise tracer.ExportError(f"Unknown Java display format {format!r}")
    with pathlib.Path(path).open("rb") as source:
        encoded = source.read()
        identity = os.fstat(source.fileno())
    trace = native.loads(encoded)
    if trace.language != "java":
        raise tracer.ExportError("Expected a native Java trace")
    if trace.multithread and format == "pytutor":
        raise tracer.ExportError("Python Tutor cannot show multithread traces")
    if cause_error := unknown_thread_cause(trace):
        raise tracer.ExportError(cause_error)
    if not isinstance(receipt, JavaTraceReceipt):
        raise tracer.ExportError(
            "Missing save receipt for original Java job facts"
        )
    if not identity.st_ino or not os.path.samestat(receipt._identity, identity):
        raise tracer.ExportError("Receipt belongs to a different Java save")
    if (
        receipt._identity.st_mtime_ns != identity.st_mtime_ns
        or hashlib.sha256(encoded).digest() != receipt._digest
    ):
        raise tracer.ExportError("Edited recording invalidates job counters")
    return encode(trace, receipt._facts, format)


def encode(
    trace: core.Trace | None, facts: tracer.Result, format_name: str
) -> bytes:
    """Combines a native recording with the same job's display facts.

    Args:
        trace: Adapted or reloaded observations, absent before capture.
        facts: Original result with the capture removed.
        format_name: Requested v1 writer.

    Returns:
        One complete result envelope, including pre-guest failures.

    Raises:
        tracer.ExportError: The observations cannot be represented.
    """
    if trace is None:
        return tracer.dumps(facts, format=format_name)
    cursor = trace.final_input
    recording = tracer.Capture(
        steps=tuple(map(_step, trace.steps)),
        stdout=(trace.stdout.chunks, trace.stdout.truncated),
        stderr=(trace.stderr.chunks, trace.stderr.truncated),
        final_input=(cursor.kind, cursor.position, cursor.unit),
        completeness=trace.completeness,
        stop_reason=trace.stop_reason,
        provenance=dict(trace.provenance),
        multithread=trace.multithread,
    )
    outcome = trace.guest_outcome
    result = facts._replace(
        capture=recording,
        guest_outcome=(outcome.kind, outcome.exception_type),
        guest_exit_code=outcome.exit_code,
    )
    return tracer.dumps(result, format=format_name)
