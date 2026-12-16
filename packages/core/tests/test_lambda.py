"""Checks reconstructed Java methods independently of captured fields."""

import dataclasses
import json
import unittest

import codevis_core as core
import java_examples as examples
import trace_comparison
from codevis_core import java, native

_METHOD = "int read() {\r\n    return word.length(); // keep me\r\n}"
_FEATURE = "java.lambda"


def _modern() -> dict:
    """Builds a modern step with aliases and a separate bound method.

    Returns:
        Handwritten input with no captured fields reported for the lambda.
    """
    return {
        "steps": [
            {
                "callStack": [
                    {
                        "callId": 0,
                        "methodName": "main",
                        "line": 4,
                        "locals": [
                            {
                                "name": name,
                                "type": "Reader",
                                "value": {"ref": key},
                            }
                            for name, key in (
                                ("a", 1),
                                ("alias", 1),
                                ("bound", 2),
                            )
                        ],
                    }
                ],
                "heap": {
                    "1": {
                        "type": "lambda",
                        "kind": "lambda",
                        "sam": _METHOD,
                        "fields": None,
                        "elements": None,
                        "value": None,
                    },
                    "2": {
                        "type": "Readerλ",
                        "kind": "object",
                        "sam": None,
                        "fields": [
                            {
                                "name": "receiver",
                                "type": "String",
                                "value": {"ref": 3},
                                "final": True,
                            }
                        ],
                    },
                    "3": {"type": "String", "kind": "string", "value": "ABC"},
                },
            }
        ],
    }


class LambdaTest(unittest.TestCase):
    """Exercises feature negotiation and the two Java input paths."""

    def test_combined_features(self) -> None:
        """Accepts lambda and exit features in any order."""
        trace = dataclasses.replace(
            core.loads(json.dumps(_modern())),
            guest_outcome=core.GuestOutcome(exit_code=7),
        )
        doc = json.loads(native.dumps(trace))
        self.assertCountEqual(
            doc["required_features"],
            [_FEATURE, "guest.exit_code", "guest.nonzero_exit"],
        )
        doc["required_features"].reverse()
        loaded = native.loads(json.dumps(doc))
        self.assertEqual(native.dumps(loaded), native.dumps(trace))

    def test_modern(self) -> None:
        """Keeps aliasing, text and receiver identity through native reload."""
        trace = core.loads(json.dumps(_modern()))
        doc = json.loads(native.dumps(trace))
        self.assertEqual(doc["required_features"], [_FEATURE])
        objects = doc["steps"][0]["objects"]
        self.assertEqual(
            objects["1"], {"kind": "lambda", "type": "lambda", "sam": _METHOD}
        )
        self.assertEqual(objects["2"]["kind"], "object")
        saved = core.loads(json.dumps(doc))
        self.assertEqual(
            trace_comparison.observations(trace),
            trace_comparison.observations(saved),
        )
        step = saved.snapshot(1)
        lambda_ref, alias, bound = step.threads[0].frames[0].locals.values()
        self.assertTrue(step.aliases(lambda_ref, alias))
        self.assertEqual(
            step.resolve(lambda_ref).lambda_method, java.Lambda(_METHOD)
        )
        self.assertEqual(step.resolve(lambda_ref).contents, core.Unavailable())
        self.assertIsNone(step.resolve(bound).lambda_method)
        self.assertEqual(
            step.resolve(bound).contents, {"receiver": core.Reference("3")}
        )
        doc["steps"][0]["objects"]["1"]["sam"] += " "
        self.assertNotEqual(
            trace_comparison.observations(core.loads(json.dumps(doc))),
            trace_comparison.observations(saved),
        )

    def test_modern_fields(self) -> None:
        """Preserves explicitly reported fields even with method text."""
        doc = _modern()
        heap = doc["steps"][0]["heap"]
        for fields, expected in (
            ([], {}),
            (heap["2"]["fields"], {"receiver": core.Reference("3")}),
        ):
            heap["1"]["fields"] = fields
            saved = native.loads(native.dumps(core.loads(json.dumps(doc))))
            state = saved.snapshot(1).objects["1"]
            self.assertEqual(state.lambda_method, java.Lambda(_METHOD))
            self.assertEqual(state.contents, expected)

    def test_typed(self) -> None:
        """Keeps absent, empty and populated captures separate from text."""
        capture = {"x": ("declared", "String", True, ("ref", "s"))}
        steps = tuple(
            examples.Step(
                examples.Heap(
                    f=("lambda", "Reader", _METHOD, fields),
                    s=("string", "String", "ABC"),
                ),
                {"Test.f": ("ref", "f")},
            )
            for fields in (None, {}, capture)
        )
        for producer in examples.PRODUCERS:
            result = producer(
                examples.Recording(steps), (), None, ("success", None)
            )
            trace = java.adapt(result).trace
            assert trace is not None
            saved = native.loads(native.dumps(trace))
            self.assertEqual(
                trace_comparison.observations(saved),
                trace_comparison.observations(trace),
            )
            states = [s.objects["f"] for s in saved.steps]
            for state in states:
                self.assertEqual(state.lambda_method, java.Lambda(_METHOD))
            self.assertEqual(states[0].contents, core.Unavailable())
            self.assertEqual(states[1].contents, {})
            self.assertEqual(states[2].contents, {"x": core.Reference("s")})
            self.assertEqual(
                states[2].declarations, {"x": java.Declaration("String", True)}
            )

    def test_features(self) -> None:
        """Requires the flag exactly when at least one step needs it."""
        trace = core.loads(json.dumps(_modern()))
        ordinary = core.Snapshot((), {})
        mixed = dataclasses.replace(trace, steps=(ordinary, *trace.steps))
        doc = json.loads(native.dumps(mixed))
        self.assertEqual(doc["required_features"], [_FEATURE])
        doc["required_features"] = []
        with self.assertRaises(ValueError):
            core.loads(json.dumps(doc))
        doc["required_features"] = [_FEATURE, "future"]
        with self.assertRaises(native.UnsupportedTraceError):
            core.loads(json.dumps(doc))
        plain = dataclasses.replace(trace, steps=(ordinary,))
        doc = json.loads(native.dumps(plain))
        self.assertEqual(doc["required_features"], [])
        doc["required_features"] = [_FEATURE]
        with self.assertRaises(ValueError):
            core.loads(json.dumps(doc))

    def test_edited_extension(self) -> None:
        """Protects unknown extensions when the method changes."""
        doc = json.loads(native.dumps(core.loads(json.dumps(_modern()))))
        doc["steps"][0]["objects"]["1"]["extensions"] = {
            "example.org/editor": {"offset": 7}
        }
        trace = native.loads(json.dumps(doc))
        self.assertEqual(json.loads(native.dumps(trace)), doc)
        step = trace.snapshot(1)
        edited = dataclasses.replace(
            step.objects["1"],
            lambda_method=java.Lambda("int read() { return 0; }"),
        )
        updated = dataclasses.replace(
            step, objects={**step.objects, "1": edited}
        )
        changed = dataclasses.replace(trace, steps=(updated,))
        with self.assertRaises(native.UnsafeEditError):
            native.dumps(changed)
        native_bytes = native.dumps(changed, discard_extensions=True)
        self.assertEqual(
            json.loads(native_bytes)["required_features"], [_FEATURE]
        )
        self.assertEqual(native.loads(native_bytes), changed)

    def test_invalid(self) -> None:
        """Rejects malformed text, contradictory state and dangling fields."""
        for change in (
            {"sam": None},
            {"sam": "  "},
            {"sam": 1},
            {"elements": []},
            {"value": "x"},
            {"kind": "object", "fields": []},
        ):
            doc = _modern()
            doc["steps"][0]["heap"]["1"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                core.loads(json.dumps(doc))
        trace = core.loads(json.dumps(_modern()))
        for change in (
            {"sam": None},
            {"sam": ""},
            {"fields": None},
            {"fields": {"r": {"kind": "ref", "id": "missing"}}},
            {"kind": "object", "fields": {}},
        ):
            doc = json.loads(native.dumps(trace))
            doc["steps"][0]["objects"]["1"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                core.loads(json.dumps(doc))
        with self.assertRaises(ValueError):
            core.ObjectState("Bad", (), lambda_method=java.Lambda(_METHOD))
