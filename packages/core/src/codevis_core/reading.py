"""Selects a trace reader from an explicit format or the document itself."""

import pathlib
from typing import Literal

from codevis_core import _envelope, _json, _modern, native, snapshots


class AmbiguousFormatError(ValueError):
    """The document mixes incompatible trace structures."""


def loads(
    data: bytes | str,
    *,
    format: Literal["codevis", "modern"] | None = None,  # noqa: A002 - public keyword
) -> snapshots.Trace:
    """Reads one trace in memory without running any guest code.

    Args:
        data: UTF-8 JSON bytes or decoded text.
        format: Optional reader selection. A conflicting header is an error.

    Returns:
        A validated, immutable trace.

    Raises:
        native.UnknownFormatError: No supported format matches the input.
        AmbiguousFormatError: The document mixes trace representations.
        native.UnsupportedTraceError: Required behavior is unsupported.
        ValueError: The selected format, document or observations are invalid.
        TypeError: The input is neither bytes nor text.
    """
    if format not in (None, "codevis", "modern"):
        raise ValueError(f"Unknown reader {format!r}")
    doc, original = _json.parse(data)
    if not isinstance(doc, dict):
        raise native.UnknownFormatError("Expected a trace document")
    marker = doc.get("format")
    if marker == native._FORMAT or format == "codevis":
        trace = native._decode(doc, original)
        if format == "modern":
            raise ValueError("Expected modern Java JSON, found Codevis")
        return trace
    if "format" in doc and marker != "modern":
        raise native.UnknownFormatError(f"Unknown trace format {marker!r}")
    steps = doc.get("steps")
    groups = doc.get("breakpoints")
    if not (
        marker
        or format
        or isinstance(groups, dict)
        or (
            isinstance(steps, list)
            and steps
            and isinstance(steps[0], dict)
            and "callStack" in steps[0]
        )
    ):
        raise native.UnknownFormatError("Unrecognized trace structure")
    has_envelope = "schemaVersion" in doc or "trace" in doc
    if has_envelope and ("steps" in doc or "breakpoints" in doc):
        raise AmbiguousFormatError("Conflicting trace structures")
    if (steps is not None and groups is not None) or doc.keys() & {
        "version",
        "required_features",
        "streams",
        "capture",
        "guest_outcome",
    }:
        raise AmbiguousFormatError("Conflicting trace structures")
    try:
        if has_envelope:
            return _envelope.read(doc)
        return _modern.read(doc)
    except (KeyError, TypeError, OverflowError) as error:
        raise ValueError(f"Invalid modern Java record: {error}") from error


def load(
    path: str | pathlib.Path,
    *,
    format: Literal["codevis", "modern"] | None = None,  # noqa: A002 - public keyword
) -> snapshots.Trace:
    """Reads a saved trace and closes the file without starting Java.

    Args:
        path: File containing one UTF-8 trace.
        format: Optional reader selection, as for loads.

    Returns:
        A validated, immutable trace.

    Raises:
        OSError: The file could not be read.
        ValueError: The format is unknown, ambiguous, unsupported or malformed.
    """
    return loads(pathlib.Path(path).read_bytes(), format=format)
