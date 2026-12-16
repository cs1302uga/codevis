"""Defines independent Java observations without importing any Codevis type."""

import dataclasses
from collections.abc import Mapping
from typing import Literal, NamedTuple

type Cursor = (
    tuple[Literal["exact", "upper_bound"], int, str]
    | tuple[Literal["unknown"], None, None]
)
type Outcome = tuple[
    Literal["unknown", "success", "nonzero_exit", "uncaught_exception"],
    str | None,
]


class Heap(dict[str, tuple]):
    """A weak-referenceable producer table for checking storage ownership."""


class Step(NamedTuple):
    """A committed observation.

    Attributes:
        objects: Java state records by trace-wide ID.
        threads: Thread IDs paired with oldest-first stacks.
        statics: Class-qualified static fields.
        input: Input observation when the step committed.
        visible_chunks: Number of visible chunks on each output stream.
        cause: Observed reason for this snapshot, including any return ID.
        triggering_thread_id: Thread that triggered a multithread snapshot.
        thread_details: Name and state keyed by observed thread ID.
    """

    objects: Heap
    statics: Mapping[str, tuple]
    threads: tuple = ()
    input: Cursor = ("unknown", None, None)
    visible_chunks: tuple[int, int] = (0, 0)
    cause: tuple = ("unknown",)
    triggering_thread_id: str | None = None
    thread_details: Mapping[str, tuple[str, str]] | None = None


@dataclasses.dataclass(frozen=True)
class Recording:
    """An example producer's capture.

    Attributes:
        steps: Ordered observations.
        stdout: Retained output with its truncation flag.
        stderr: Retained errors with their truncation flag.
        final_input: Consumption observed at capture end.
        completeness: Whether capture completed.
        stop_reason: Cause of interruption.
        provenance: Recorded execution metadata.
        multithread: Whether the producer recorded Java thread context.
    """

    steps: tuple[Step, ...]
    stdout: tuple[tuple[str, ...], bool] = ((), False)
    stderr: tuple[tuple[str, ...], bool] = ((), False)
    final_input: Cursor = ("unknown", None, None)
    completeness: Literal["complete", "incomplete"] = "complete"
    stop_reason: Literal["deadline"] | None = None
    provenance: Mapping[str, str] = dataclasses.field(default_factory=dict)
    multithread: bool = False


class TupleResult(NamedTuple):
    """A positional producer with named fields.

    Attributes:
        capture: Optional recording.
        diagnostics: Per-request messages.
        label_quality: Quality of observed labels.
        guest_outcome: Termination evidence when a guest ran.
        guest_exit_code: Observed process status when available.
    """

    capture: Recording | None
    diagnostics: tuple[str, ...]
    label_quality: str | None
    guest_outcome: Outcome | None
    guest_exit_code: int | None = None


@dataclasses.dataclass(frozen=True)
class RecordResult:
    """A second producer with an additional internal field.

    Attributes:
        capture: Optional recording.
        diagnostics: Per-request messages.
        label_quality: Quality of observed labels.
        guest_outcome: Termination evidence when a guest ran.
        worker: Private implementation detail outside the consumer contract.
        guest_exit_code: Observed process status when available.
    """

    capture: Recording | None
    diagnostics: tuple[str, ...]
    label_quality: str | None
    guest_outcome: Outcome | None
    worker: int = 17
    guest_exit_code: int | None = None


PRODUCERS = (TupleResult, RecordResult)
