"""Compares recorded observations in small conformance fixtures."""

import dataclasses
import itertools
from collections.abc import Mapping

import codevis_core as core
from codevis_core import java


def inspect_pair(
    trace: core.Trace, step: int
) -> tuple[bool, core.ObjectState, core.ObjectState]:
    """Inspects two locals at one step without replay or heap traversal.

    Args:
        trace: Recording whose first thread has locals a and b.
        step: One-based observation number.

    Returns:
        Whether the locals alias and the state reached through each.
    """
    snapshot = trace.snapshot(step)
    names = snapshot.threads[0].frames[-1].locals
    first_ref, second_ref = names["a"], names["b"]
    return (
        snapshot.aliases(first_ref, second_ref),
        snapshot.resolve(first_ref),
        snapshot.resolve(second_ref),
    )


def observations(trace: core.Trace) -> tuple:
    """Numbers opaque identities in first-observation order for comparison.

    IDs persist across steps. Java multithread captures share thread and
    object IDs. Other captures keep all three ID spaces independent.
    Visit roots before their targets so table insertion order does not
    change comparisons of reachable objects. For disconnected objects
    without any observed root, fixtures supply a consistent table order.

    Args:
        trace: A constructed, loaded or adapted trace.

    Returns:
        Comparable capture facts and ordered public observations.
    """
    calls: dict[str, int] = {}
    objects: dict[str, int] = {}
    threads: dict[str, int] = objects if trace.multithread else {}

    def inspect(step: core.Snapshot) -> tuple:
        """Compares one state using IDs shared across the recording.

        Args:
            step: A committed observation.

        Returns:
            Input, output boundaries, stacks and recorded state.
        """
        pending: list[str] = []
        seen: set[str] = set()

        def identify(key: str) -> int:
            """Queues a target once per snapshot, including cyclic targets.

            Args:
                key: Trace-wide object ID.

            Returns:
                The ordinal assigned when the object was first observed.
            """
            if key not in seen:
                seen.add(key)
                pending.append(key)
            return objects.setdefault(key, len(objects))

        def value(binding: core.Value) -> object:
            """Replaces references with their trace-wide ordinals.

            Args:
                binding: One local, field or element.

            Returns:
                A reference ordinal or the original typed observation.
            """
            if isinstance(binding, core.Reference):
                return identify(binding.object_id)
            return binding

        def bindings(slots: Mapping[str, core.Value]) -> tuple:
            """Preserves name order and the alias relationships of bindings.

            Args:
                slots: Named observations from this step.

            Returns:
                Ordered pairs with normalized reference targets.
            """
            return tuple(
                (name, value(binding)) for name, binding in slots.items()
            )

        stacks = []
        for thread in step.threads:
            frames = tuple(
                (
                    calls.setdefault(f.id, len(calls)),
                    f.method,
                    f.file,
                    f.line,
                    bindings(f.locals),
                    f.declarations,
                )
                for f in thread.frames
            )
            ordinal = threads.setdefault(thread.id, len(threads))
            stacks.append((ordinal, thread.name, thread.state, frames))
        cause = step.cause
        if cause[0] == "method_exit":
            cause = (cause[0], calls[cause[1]], cause[2])
        statics = bindings(step.statics)
        heap = {}
        # Exhaust all references before seeding another disconnected graph.
        for key in itertools.chain((None,), step.objects):
            if key is not None and key not in seen:
                identify(key)
            while pending:
                target = pending.pop()
                state = step.objects[target]
                contents = state.contents
                if isinstance(contents, Mapping):
                    payload = ("fields", bindings(contents))
                elif isinstance(contents, tuple):
                    payload = ("elements", tuple(map(value, contents)))
                elif isinstance(contents, java.Set):
                    payload = ("set", tuple(map(value, contents.elements)))
                elif isinstance(contents, java.Map):
                    pairs = ((value(k), value(v)) for k, v in contents.entries)
                    payload = ("map", tuple(pairs))
                else:
                    payload = contents
                heap[objects[target]] = (
                    state.type_name,
                    payload,
                    state.declarations,
                    state.lambda_method,
                )
        return (
            cause,
            threads.get(step.triggering_thread_id)
            if step.triggering_thread_id is not None
            else None,
            step.input,
            step.stdout_chunks,
            step.stderr_chunks,
            stacks,
            statics,
            step.declarations,
            heap,
        )

    return dataclasses.replace(trace, steps=()), tuple(
        map(inspect, trace.steps)
    )
