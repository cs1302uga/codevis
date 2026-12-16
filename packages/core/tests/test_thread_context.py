"""Checks Java thread context through adaptation and native storage."""

import dataclasses
import json
import unittest

import codevis_core as core
import java_examples as examples
from codevis_core import java, native
from trace_comparison import observations

_FEATURE = "java.multithread"


def _adapt(*steps: examples.Step, is_multithread: bool = True) -> core.Trace:
    """Adapts an independent recording with an explicit mode.

    Args:
        *steps: Committed Java observations.
        is_multithread: Whether the recording contains thread context.

    Returns:
        The resulting core trace.
    """
    source = examples.Recording(steps, multithread=is_multithread)
    result = examples.TupleResult(source, (), None, ("unknown", None))
    trace = java.adapt(result).trace
    assert trace is not None
    return trace


_FIRST = examples.Step(
    examples.Heap(),
    {},
    (("a", ()),),
    triggering_thread_id="a",
    thread_details={"a": ("", "UNKNOWN")},
)
_LAST = _FIRST._replace(
    threads=(("a", ()), ("b", ())),
    cause=("thread_death",),
    triggering_thread_id="b",
    thread_details={"b": ("same", "TERMINATED"), "a": ("same", "WAITING")},
)


class ThreadContextTest(unittest.TestCase):
    """Distinguishes mode, thread identity and the event at each snapshot."""

    def test_empty_and_unknown(self) -> None:
        """Thread mode survives zero steps and removal of the last cause."""
        trace = _adapt(_FIRST, _LAST)
        for steps in ((), trace.steps[:1]):
            current = dataclasses.replace(trace, steps=steps)
            raw = native.dumps(current)
            doc = json.loads(raw)
            self.assertIs(doc["capture"]["multithread"], True)
            self.assertEqual(doc["required_features"], [_FEATURE])
            self.assertEqual(native.loads(raw), current)
        single = json.loads(native.dumps(_adapt(is_multithread=False)))
        self.assertNotIn("multithread", single["capture"])
        self.assertNotIn(_FEATURE, single["required_features"])

    def test_trigger_and_rename(self) -> None:
        """Preserves a second trigger even with identical names and stacks."""
        trace = _adapt(_FIRST, _LAST)
        self.assertTrue(trace.multithread)
        first, last = trace.steps
        self.assertEqual(first.threads[0].name, "")
        self.assertEqual(first.threads[0].state, "UNKNOWN")
        self.assertEqual(last.triggering_thread_id, "b")
        self.assertEqual(
            [(t.id, t.name, t.state) for t in last.threads],
            [("a", "same", "WAITING"), ("b", "same", "TERMINATED")],
        )
        raw = native.dumps(trace)
        doc = json.loads(raw)
        self.assertCountEqual(
            doc["required_features"], [_FEATURE, "java.step_cause"]
        )
        self.assertEqual(doc["steps"][1]["triggering_thread_id"], "b")
        self.assertEqual(doc["steps"][0]["threads"][0]["name"], "")
        self.assertEqual(native.loads(raw), trace)
        with self.assertRaises(ValueError):
            _adapt(
                _LAST,
                _FIRST._replace(
                    threads=(("b", ()),),
                    triggering_thread_id="b",
                    thread_details={"b": ("new", "NEW")},
                ),
            )

    def test_return_trigger(self) -> None:
        """Binds a return to the triggering stack even with two live calls."""
        step = _FIRST._replace(
            threads=(
                ("a", (("1", "main", {}, None, None),)),
                ("b", (("2", "work", {}, None, None),)),
            ),
            thread_details={"a": ("", "RUNNABLE"), "b": ("", "RUNNABLE")},
            cause=("method_exit", "2", False),
            triggering_thread_id="b",
        )
        trace = _adapt(step)
        self.assertEqual(native.loads(native.dumps(trace)), trace)
        with self.assertRaises(ValueError):
            _adapt(step._replace(triggering_thread_id="a"))
        with self.assertRaises(ValueError):
            _adapt(
                step._replace(
                    cause=("thread_death",),
                    thread_details={
                        "a": ("", "RUNNABLE"),
                        "b": ("", "TERMINATED"),
                    },
                )
            )

    def test_inconsistent_producer(self) -> None:
        """Rejects missing or extraneous observations and impossible deaths."""
        for step in (
            _FIRST._replace(triggering_thread_id="missing"),
            _FIRST._replace(triggering_thread_id=None),
            _FIRST._replace(thread_details=None),
            _FIRST._replace(thread_details={}),
            _FIRST._replace(
                thread_details={"a": ("", "NEW"), "b": ("", "NEW")}
            ),
            _FIRST._replace(thread_details={"a": ("", "MISSING")}),
            _FIRST._replace(cause=("thread_death",)),
            _LAST._replace(triggering_thread_id="a"),
        ):
            with self.subTest(step=step), self.assertRaises(ValueError):
                _adapt(step)
        with self.assertRaises(ValueError):
            _adapt(_FIRST, is_multithread=False)
        with self.assertRaises(ValueError):
            _adapt(examples.Step(examples.Heap(), {}))
        with self.assertRaises(ValueError):
            core.Trace("python", (), multithread=True)

    def test_invalid_native(self) -> None:
        """Requires a matching feature, mode, trigger, name and state."""
        raw = native.dumps(_adapt(_FIRST))
        for path in (
            ("capture", "multithread"),
            ("steps", 0, "triggering_thread_id"),
            ("steps", 0, "threads", 0, "name"),
            ("steps", 0, "threads", 0, "state"),
        ):
            for invalid_field in (None, False, 1):
                doc = json.loads(raw)
                target = doc
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = invalid_field
                with (
                    self.subTest(path=path, value=invalid_field),
                    self.assertRaises(ValueError),
                ):
                    native.loads(json.dumps(doc))
                del target[path[-1]]
                with self.assertRaises(ValueError):
                    native.loads(json.dumps(doc))
        doc = json.loads(raw)
        doc["steps"][0]["threads"][0].update(name=None, state=None)
        with self.assertRaises(ValueError):
            native.loads(json.dumps(doc))
        for features in ([], [_FEATURE, _FEATURE]):
            doc = json.loads(raw)
            doc["required_features"] = features
            with self.assertRaises(ValueError):
                native.loads(json.dumps(doc))

    def test_edit_with_extensions(self) -> None:
        """Protects unknown extensions attached to an observed thread."""
        doc = json.loads(native.dumps(_adapt(_FIRST)))
        doc["steps"][0]["threads"][0]["extensions"] = {"extra": {"id": "a"}}
        raw = json.dumps(doc).encode()
        trace = native.loads(raw)
        self.assertEqual(native.dumps(trace), raw)
        with self.assertRaises(native.UnsafeEditError):
            native.dumps(dataclasses.replace(trace, steps=()))

    def test_thread_object_identity(self) -> None:
        """Only Java multithread captures link thread IDs to heap IDs."""

        def sample(thread_id: str, target: str, is_multithread: bool) -> tuple:
            """Compares a stack and a reference to a worker.

            Args:
                thread_id: The observed thread.
                target: The referenced worker object.
                is_multithread: Whether the shared Java namespace applies.

            Returns:
                The normalized trace observations.
            """
            thread = core.Thread(
                thread_id,
                (),
                name="w" if is_multithread else None,
                state="BLOCKED" if is_multithread else None,
            )
            step = core.Snapshot(
                (thread,),
                {target: core.ObjectState("Worker", {})},
                {"worker": core.Reference(target)},
                triggering_thread_id=thread_id if is_multithread else None,
            )
            return observations(
                core.Trace(
                    "java" if is_multithread else "python",
                    (step,),
                    multithread=is_multithread,
                )
            )

        self.assertEqual(sample("7", "7", True), sample("8", "8", True))
        self.assertNotEqual(sample("7", "7", True), sample("7", "8", True))
        self.assertEqual(sample("7", "7", False), sample("7", "8", False))
