"""Checks independent guest exit evidence across adaptation and native I/O."""

import dataclasses
import json
import unittest
from types import SimpleNamespace

import codevis_core as core
import java_examples as examples
from codevis_core import java, native

_FEATURE = "guest.exit_code"
_NONZERO = "guest.nonzero_exit"


class ExitCodeTest(unittest.TestCase):
    """Checks that zero, missing and failed guest exits remain distinct."""

    def test_adapt(self) -> None:
        """Distinguishes observed exits even when no step was committed."""
        result = SimpleNamespace(
            diagnostics=(),
            label_quality=None,
            guest_outcome=("unknown", None),
            capture=SimpleNamespace(
                steps=(),
                stdout=((), False),
                stderr=((), False),
                final_input=("unknown", None, None),
                completeness="incomplete",
                stop_reason=None,
                provenance={},
            ),
        )
        original = java.adapt(result).trace
        assert original is not None
        plain = native.dumps(original)
        self.assertEqual(
            json.loads(plain)["guest_outcome"], {"kind": "unknown"}
        )
        self.assertEqual(json.loads(plain)["required_features"], [])
        for code in (0, 1, 7, -1):
            with self.subTest(code=code):
                result.guest_exit_code = code
                adapted = java.adapt(result)
                assert adapted.trace is not None
                native_bytes = native.dumps(adapted.trace)
                doc = json.loads(native_bytes)
                kind = "nonzero_exit" if code else "unknown"
                self.assertCountEqual(
                    doc["required_features"],
                    [_FEATURE, _NONZERO] if code else [_FEATURE],
                )
                self.assertEqual(
                    doc["guest_outcome"], {"kind": kind, "exit_code": code}
                )
                loaded = native.loads(native_bytes)
                self.assertEqual(loaded.guest_outcome, adapted.guest_outcome)
                self.assertEqual(loaded.guest_outcome.exit_code, code)
                self.assertEqual(
                    loaded.render_decision(), core.RenderDecision.NO_STEPS
                )
                self.assertFalse(loaded.cache_eligible)
                edited = dataclasses.replace(
                    loaded, guest_outcome=core.GuestOutcome()
                )
                self.assertEqual(native.dumps(edited), plain)
        result.guest_outcome = ("uncaught_exception", "ExampleError")
        result.guest_exit_code = 1
        trace = java.adapt(result).trace
        assert trace is not None
        self.assertEqual(
            native.loads(native.dumps(trace)).guest_outcome,
            core.GuestOutcome("uncaught_exception", "ExampleError", 1),
        )
        result.capture = None
        result.guest_outcome = None
        with self.assertRaises(ValueError):
            java.adapt(result)

    def test_typed_exit(self) -> None:
        """Retains an explicit failed exit even without a capture."""
        for producer in examples.PRODUCERS:
            result = producer(
                capture=None,
                diagnostics=(),
                label_quality=None,
                guest_outcome=("nonzero_exit", None),
                guest_exit_code=7,
            )
            adapted = java.adapt(result)
            self.assertIsNone(adapted.trace)
            self.assertEqual(
                adapted.guest_outcome,
                core.GuestOutcome("nonzero_exit", exit_code=7),
            )

    def test_previous_encoding(self) -> None:
        """Classifies earlier records while preserving opaque extensions."""
        doc = json.loads(native.dumps(core.Trace("java", ())))
        doc["required_features"] = [_FEATURE]
        doc["guest_outcome"] = {"kind": "unknown", "exit_code": 7}
        trace = native.loads(json.dumps(doc))
        self.assertEqual(trace.guest_outcome.kind, "nonzero_exit")
        self.assertEqual(trace.guest_outcome.exit_code, 7)
        updated = json.loads(native.dumps(trace))
        self.assertEqual(updated["guest_outcome"]["kind"], "nonzero_exit")
        self.assertCountEqual(
            updated["required_features"], [_FEATURE, _NONZERO]
        )
        doc["guest_outcome"]["extensions"] = {"example.org/label": "old"}
        original = json.dumps(doc).encode()
        retained = native.loads(original)
        self.assertEqual(retained.guest_outcome, trace.guest_outcome)
        self.assertEqual(native.dumps(retained), original)

    def test_nonzero_contract(self) -> None:
        """Requires a nonzero integer and features matching the encoded kind."""
        for code in (None, 0, False, True):
            with self.subTest(code=code), self.assertRaises(ValueError):
                core.GuestOutcome("nonzero_exit", exit_code=code)
        with self.assertRaises(ValueError):
            core.GuestOutcome("nonzero_exit", "ExampleError", 7)
        doc = json.loads(native.dumps(core.Trace("java", ())))
        doc["guest_outcome"] = {"kind": "nonzero_exit", "exit_code": 7}
        for flags in ([_FEATURE], [_NONZERO], [_FEATURE, _NONZERO, _NONZERO]):
            doc["required_features"] = flags
            with self.assertRaises(ValueError):
                native.loads(json.dumps(doc))
        doc["required_features"] = [_FEATURE, _NONZERO]
        doc["guest_outcome"]["kind"] = "unknown"
        with self.assertRaises(ValueError):
            native.loads(json.dumps(doc))

    def test_outcomes(self) -> None:
        """Keeps exception evidence and requires permission for failed exits."""
        trace = core.loads('{"steps":[{"callStack":[]}]}')
        for outcome in (
            core.GuestOutcome("nonzero_exit", exit_code=7),
            core.GuestOutcome("uncaught_exception", "ExampleError", 1),
        ):
            saved = native.dumps(
                dataclasses.replace(
                    trace, completeness="complete", guest_outcome=outcome
                )
            )
            loaded = native.loads(saved)
            self.assertEqual(loaded.guest_outcome, outcome)
            self.assertFalse(loaded.cache_eligible)
            self.assertEqual(
                loaded.render_decision(), core.RenderDecision.NEEDS_PERMISSION
            )
            self.assertEqual(
                loaded.render_decision(allow_incomplete=True),
                core.RenderDecision.MARKED,
            )
        successful = dataclasses.replace(
            trace,
            completeness="complete",
            guest_outcome=core.GuestOutcome("success", exit_code=0),
        )
        self.assertTrue(native.loads(native.dumps(successful)).cache_eligible)

    def test_invalid(self) -> None:
        """Rejects inconsistent features, false successes and non-integers."""
        doc = json.loads(native.dumps(core.Trace("java", ())))
        doc["required_features"] = [_FEATURE]
        with self.assertRaises(ValueError):
            native.loads(json.dumps(doc))
        for invalid_code in (None, False, True, 1.0, "7"):
            with (
                self.subTest(value=invalid_code),
                self.assertRaises(ValueError),
            ):
                doc["guest_outcome"]["exit_code"] = invalid_code
                native.loads(json.dumps(doc))
        doc["guest_outcome"]["exit_code"] = 7
        for flags in ([], [_FEATURE, _FEATURE]):
            doc["required_features"] = flags
            with self.assertRaises(ValueError):
                native.loads(json.dumps(doc))
        with self.assertRaises(ValueError):
            core.GuestOutcome("success", exit_code=7)
