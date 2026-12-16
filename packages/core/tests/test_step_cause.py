"""Checks observed Java snapshot causes independently of guest termination."""

import dataclasses
import json
import types
import unittest

import codevis_core as core
import java_examples as examples
import trace_comparison
from codevis_core import java, native

_FEATURE = "java.step_cause"


def _returned(key: str, is_entry: bool) -> core.Snapshot:
    """Builds a final-only return with an opaque invocation ID.

    Args:
        key: Returning invocation.
        is_entry: Whether this invocation launched the job.

    Returns:
        A snapshot with the returning frame still present.
    """
    thread = core.Thread("t", (core.Frame(key, "main", {}),))
    return core.Snapshot((thread,), {}, cause=("method_exit", key, is_entry))


class StepCauseTest(unittest.TestCase):
    """Preserves one cause per committed observation across representations."""

    def test_recursive_return_and_exception(self) -> None:
        """Keeps an inner return distinct from the outer throw and outcome."""
        outer = ("7", "main", {}, "Main.java", 4)
        inner = ("0", "main", {}, "Main.java", 4)
        calls = (("t", (outer, inner)),)
        step = examples.Step(examples.Heap(), {}, calls, cause=("line_step",))
        steps = (
            step,
            step._replace(cause=("method_exit", "0", False)),
            step._replace(threads=(("t", (outer,)),), cause=("exception",)),
        )
        source = examples.Recording(steps, stdout=(("later",), False))
        for producer in examples.PRODUCERS:
            result = producer(source, (), None, ("unknown", None))
            trace = java.adapt(result).trace
            assert trace is not None
            self.assertEqual(
                [s.cause for s in trace.steps], [s.cause for s in steps]
            )
            self.assertEqual(trace.guest_outcome, core.GuestOutcome())
            self.assertEqual(trace.output("stdout", 3), "")
            self.assertEqual(trace.output("stdout"), "later")
            self.assertEqual(native.loads(native.dumps(trace)), trace)

    def test_return_and_worker(self) -> None:
        """An observed entry return can precede later worker observations."""
        worker = core.Thread("w", ())
        start = core.Snapshot((worker,), {}, cause=("thread_start",))
        death = core.Snapshot((worker,), {}, cause=("thread_death",))
        steps = (start, _returned("0", True), death)
        trace = core.Trace(
            "java",
            steps,
            guest_outcome=core.GuestOutcome("nonzero_exit", exit_code=3),
        )
        self.assertEqual(native.loads(native.dumps(trace)), trace)
        self.assertFalse(trace.cache_eligible)
        self.assertEqual(
            trace.render_decision(),
            dataclasses.replace(
                trace,
                steps=tuple(
                    dataclasses.replace(s, cause=("unknown",)) for s in steps
                ),
            ).render_decision(),
        )

    def test_feature_and_edit(self) -> None:
        """Requires explicit uncertainty in mixed recordings only."""
        unknown = core.Snapshot((), {})
        ret = _returned("entry", True)
        trace = core.Trace(
            "java",
            (unknown, ret),
            guest_outcome=core.GuestOutcome("success", exit_code=0),
        )
        doc = json.loads(native.dumps(trace))
        self.assertCountEqual(
            doc["required_features"], [_FEATURE, "guest.exit_code"]
        )
        self.assertEqual(doc["steps"][0]["cause"], {"kind": "unknown"})
        self.assertEqual(
            doc["steps"][1]["cause"],
            {
                "kind": "method_exit",
                "call_id": "entry",
                "is_entry_invocation": True,
            },
        )
        for steps in ((), (unknown,), (ret,)):
            edited = dataclasses.replace(trace, steps=steps)
            raw = native.dumps(edited)
            document = json.loads(raw)
            self.assertEqual(
                _FEATURE in document["required_features"], ret in steps
            )
            self.assertIn("guest.exit_code", document["required_features"])
            for row in document["steps"]:
                self.assertEqual("cause" in row, ret in steps)
            self.assertEqual(native.loads(raw), edited)
        doc["steps"][1]["cause"]["extensions"] = {"extra": {"id": "entry"}}
        original = json.dumps(doc).encode()
        loaded = native.loads(original)
        self.assertEqual(native.dumps(loaded), original)
        with self.assertRaises(native.UnsafeEditError):
            native.dumps(dataclasses.replace(loaded, steps=(unknown,)))

    def test_legacy(self) -> None:
        """Missing evidence and historical events leave causes unknown."""
        step = examples.Step(examples.Heap(), {})
        fields = step._asdict()
        del fields["cause"]
        source = types.SimpleNamespace(**vars(examples.Recording(())))
        source.steps = (types.SimpleNamespace(**fields),)
        result = types.SimpleNamespace(
            capture=source,
            diagnostics=(),
            label_quality=None,
            guest_outcome=("success", None),
        )
        trace = java.adapt(result).trace
        assert trace is not None
        self.assertEqual(trace.steps[0].cause, ("unknown",))
        for event in ("step_line", "main_exit", "exception"):
            document = {"steps": [{"callStack": [], "event": event}]}
            imported = core.loads(json.dumps(document))
            self.assertEqual(imported.steps[0].cause, ("unknown",))
            self.assertNotIn(b'"cause"', native.dumps(imported))

    def test_invalid_native(self) -> None:
        """Rejects inconsistent feature declarations and malformed causes."""
        trace = core.Trace(
            "java", (core.Snapshot((), {}), _returned("7", True))
        )
        raw = native.dumps(trace)
        for features in ([], [_FEATURE, _FEATURE]):
            doc = json.loads(raw)
            doc["required_features"] = features
            with self.assertRaises(ValueError):
                native.loads(json.dumps(doc))
        doc = json.loads(raw)
        doc["required_features"] = []
        doc["steps"].pop()
        with self.assertRaises(ValueError):
            native.loads(json.dumps(doc))
        for index in (0, 1):
            doc = json.loads(raw)
            del doc["steps"][index]["cause"]
            with self.assertRaises(ValueError):
                native.loads(json.dumps(doc))
        for cause in (
            None,
            {},
            {"kind": "unknown"},
            {"kind": "new_kind"},
            {"kind": "line_step", "call_id": "7"},
            {"kind": "method_exit", "call_id": "7"},
            {"kind": "method_exit", "call_id": "7", "is_entry_invocation": 1},
            {
                "kind": "method_exit",
                "call_id": "wrong",
                "is_entry_invocation": True,
            },
        ):
            doc = json.loads(raw)
            doc["steps"][1]["cause"] = cause
            with self.subTest(cause=cause), self.assertRaises(ValueError):
                native.loads(json.dumps(doc))

    def test_call_identity(self) -> None:
        """Binds return IDs to the same invocation across names and steps."""
        first = _returned("a", True)
        renamed = _returned("b", True)
        trace = core.Trace("java", (first,))
        self.assertEqual(
            trace_comparison.observations(trace),
            trace_comparison.observations(core.Trace("java", (renamed,))),
        )
        self.assertNotEqual(
            trace_comparison.observations(trace),
            trace_comparison.observations(
                core.Trace("java", (_returned("a", False),))
            ),
        )
        for later in (
            first,
            renamed,
            dataclasses.replace(first, cause=("line_step",)),
        ):
            with self.assertRaises(ValueError):
                core.Trace("java", (first, later))
        with self.assertRaises(ValueError):
            core.Trace("python", (first,))
        for invalid in (
            (),
            ("method_exit",),
            ("method_exit", "a", 0),
            ("method_exit", 7, True),
            ("line_step", True),
            ("other",),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                dataclasses.replace(first, cause=invalid)
