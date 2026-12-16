"""Checks native exchange against independent model and file examples."""

import dataclasses
import json
import pathlib
import tempfile
import unittest

import codevis_core as core
import trace_comparison
from codevis_core import java, native, python

_EXAMPLE = pathlib.Path(__file__).with_name("interrupted.json")


def _constructed() -> core.Trace:
    """Creates a Java capture independently of the file fixture.

    Returns:
        A cancelled capture with an observed exception and later output.
    """
    alias = core.Reference("box")
    frame = core.Frame(
        "f",
        "main",
        {
            "a": alias,
            "b": alias,
            "c": java.Null("java.lang.Object"),
            "d": core.Unavailable(),
            "large": java.Primitive("long", 9223372036854775807),
            "zero": java.Primitive("float", "80000000"),
            "nan": java.Primitive("double", "7ff8000000000042"),
        },
    )
    step = core.Snapshot(
        (core.Thread("t", (frame,)),),
        {"box": core.ObjectState("int[]", core.Omitted("capture_limit"))},
        input=core.InputCursor("exact", 5, "byte"),
        stdout_chunks=1,
    )
    return core.Trace(
        "java",
        (step,),
        stdout=core.OutputStream(("A", "B")),
        stderr=core.OutputStream(("warning",), truncated=True),
        final_input=core.InputCursor("upper_bound", 5, "byte"),
        completeness="incomplete",
        stop_reason="cancelled",
        guest_outcome=core.GuestOutcome("uncaught_exception", "Error"),
        provenance={"producer": "test", "version": "3"},
    )


class NativeTest(unittest.TestCase):
    """Checks both directions without relying on paired round trips."""

    def test_read_independent_file(self) -> None:
        """Reads the interrupted fixture without borrowing earlier state."""
        trace = native.load(_EXAMPLE)
        self.assertEqual(len(trace.steps), 3)
        shared, first_state, second_state = trace_comparison.inspect_pair(
            trace, 3
        )
        self.assertTrue(shared)
        self.assertEqual(first_state.contents, core.Omitted("capture_limit"))
        self.assertEqual(second_state.contents, first_state.contents)
        self.assertEqual(
            trace.snapshot(2).resolve(core.Reference("o1")).contents,
            (java.Primitive("int", 10),),
        )
        step = trace.snapshot(3)
        names = step.threads[0].frames[0].locals
        self.assertEqual(names["c"], java.Null("java.lang.Object"))
        self.assertEqual(names["d"], core.Unavailable())
        self.assertEqual(step.input, core.InputCursor("exact", 2, "byte"))
        self.assertEqual(trace.final_input, core.InputCursor())
        self.assertEqual(trace.output("stdout", 3), "A")
        self.assertEqual(trace.output("stdout"), "AB")
        self.assertTrue(trace.stderr.truncated)
        self.assertEqual(trace.completeness, "incomplete")
        self.assertEqual(trace.stop_reason, "deadline")
        self.assertEqual(trace.guest_outcome, core.GuestOutcome())
        self.assertEqual(
            trace.provenance,
            {"producer": "hand-authored-example", "version": "1"},
        )

    def test_write_independent_recording(self) -> None:
        """Inspects wire types and facts with the standard JSON parser."""
        document = json.loads(native.dumps(_constructed()))
        self.assertEqual(document["format"], "codevis.trace")
        self.assertEqual(document["version"], {"major": 1, "minor": 0})
        self.assertEqual(document["required_features"], [])
        self.assertEqual(document["language"], "java")
        self.assertEqual(
            document["provenance"], {"producer": "test", "version": "3"}
        )
        (step,) = document["steps"]
        self.assertEqual(
            step["input"], {"kind": "exact", "unit": "byte", "position": 5}
        )
        self.assertEqual(step["visible_chunks"], {"stdout": 1, "stderr": 0})
        self.assertEqual(
            document["streams"]["stdout"],
            {"chunks": ["A", "B"], "truncated": False},
        )
        self.assertEqual(
            document["streams"]["stderr"],
            {"chunks": ["warning"], "truncated": True},
        )
        self.assertEqual(
            document["capture"],
            {
                "completeness": "incomplete",
                "stop_reason": "cancelled",
                "final_input": {
                    "kind": "upper_bound",
                    "unit": "byte",
                    "position": 5,
                },
            },
        )
        self.assertEqual(
            document["guest_outcome"],
            {"kind": "uncaught_exception", "type": "Error"},
        )
        self.assertEqual(
            step["objects"]["box"],
            {"type": "int[]", "kind": "omitted", "reason": "capture_limit"},
        )
        slots = step["threads"][0]["frames"][0]["locals"]
        self.assertEqual(slots["a"], {"kind": "ref", "id": "box"})
        self.assertEqual(slots["b"], slots["a"])
        self.assertEqual(
            slots["c"], {"kind": "null", "type": "java.lang.Object"}
        )
        self.assertEqual(slots["d"], {"kind": "unavailable"})
        for name, kind, payload in (
            ("large", "long", "9223372036854775807"),
            ("zero", "float", "80000000"),
            ("nan", "double", "7ff8000000000042"),
        ):
            self.assertEqual(
                slots[name],
                {"kind": "primitive", "type": kind, "value": payload},
            )

    def test_read_numeric_payloads_and_cursors(self) -> None:
        """Reads exact bits and distinguishes equally numbered cursor kinds."""
        document = json.loads(_EXAMPLE.read_bytes())
        step = document["steps"][2]
        step["threads"][0]["frames"][0]["locals"].update(
            {
                "large": {
                    "kind": "primitive",
                    "type": "long",
                    "value": "9223372036854775807",
                },
                "zero": {
                    "kind": "primitive",
                    "type": "float",
                    "value": "80000000",
                },
                "nan": {
                    "kind": "primitive",
                    "type": "double",
                    "value": "7ff8000000000042",
                },
            }
        )
        for kind in ("exact", "upper_bound"):
            document["capture"]["final_input"] = {
                "kind": kind,
                "unit": "byte",
                "position": 5,
            }
            trace = native.loads(json.dumps(document))
            self.assertEqual(
                trace.final_input, core.InputCursor(kind, 5, "byte")
            )
            self.assertEqual(
                trace.snapshot(3).input, core.InputCursor("exact", 2, "byte")
            )
            names = trace.snapshot(3).threads[0].frames[0].locals
            self.assertEqual(names["large"], java.Primitive("long", 2**63 - 1))
            self.assertEqual(names["zero"], java.Primitive("float", "80000000"))
            self.assertEqual(
                names["nan"], java.Primitive("double", "7ff8000000000042")
            )

    def test_python_integer_and_none(self) -> None:
        """Preserves a large Python integer and None through separate paths."""
        digits = "1" + "0" * 5000
        document = json.loads(_EXAMPLE.read_bytes())
        document["language"] = "python"
        step = document["steps"][0]
        step["objects"] = {
            "n": {"kind": "integer", "type": "int", "value": digits}
        }
        step["threads"][0]["frames"][0]["locals"] = {
            "a": {"kind": "ref", "id": "n"},
            "b": {"kind": "ref", "id": "n"},
            "empty": {"kind": "none"},
        }
        document["steps"] = [step]
        trace = native.loads(json.dumps(document))
        self.assertEqual(
            trace_comparison.inspect_pair(trace, 1)[1].contents,
            python.Integer(10**5000),
        )
        self.assertEqual(
            trace.snapshot(1).threads[0].frames[0].locals["empty"],
            python.NoneValue(),
        )
        built = core.Trace(
            "python",
            (
                core.Snapshot(
                    (),
                    {"i": core.ObjectState("int", python.Integer(10**5000))},
                    {"n": core.Reference("i"), "empty": python.NoneValue()},
                ),
            ),
        )
        saved = json.loads(native.dumps(built))["steps"][0]
        self.assertEqual(
            saved["objects"]["i"],
            {"kind": "integer", "type": "int", "value": digits},
        )
        self.assertEqual(saved["statics"]["empty"], {"kind": "none"})

    def test_round_trip(self) -> None:
        """Preserves IDs, aliases, cycles, unknown handles and provenance."""
        node = core.Reference("cell")
        scalar = core.Reference("integer")
        fields = {"next": node, "n": scalar, "empty": python.NoneValue()}
        frame = core.Frame(
            "invoke", "visit", {"a": node, "b": node}, "visit.py", 12
        )
        heap = {
            "cell": core.ObjectState("Cell", fields),
            "integer": core.ObjectState("int", python.Integer(-(2**150))),
        }
        step = core.Snapshot(
            (core.Thread("main", (frame,)),),
            heap,
            {"legacy": core.UncertainReference("99")},
        )
        metadata = {"producer": "example", "version": "2", "run": "π"}
        recording = core.Trace("python", (step,), provenance=metadata)
        metadata.clear()
        self.assertEqual(recording.provenance["run"], "π")
        for trace in (_constructed(), recording, native.load(_EXAMPLE)):
            with self.subTest(language=trace.language):
                restored = native.loads(native.dumps(trace))
                self.assertEqual(
                    trace_comparison.observations(trace),
                    trace_comparison.observations(restored),
                )
                self.assertEqual(trace, restored)
                self.assertEqual(
                    trace_comparison.inspect_pair(trace, len(trace.steps)),
                    trace_comparison.inspect_pair(restored, len(trace.steps)),
                )

    def test_scoped_extensions_and_edit(self) -> None:
        """Keeps optional fields in place and refuses an unsafe ID change."""
        document = json.loads(_EXAMPLE.read_bytes())
        document["version"]["minor"] = 1
        extension = {
            "example.org/teaching": {"highlight": "o1", "tags": [1, None, "x"]}
        }
        step = document["steps"][2]
        step["extensions"] = extension
        step["objects"]["o1"]["extensions"] = extension
        step["threads"][0]["frames"][0]["extensions"] = extension
        document["extensions"] = {"example.org/display": {"mode": "demo"}}
        trace = native.loads(json.dumps(document))
        self.assertEqual(
            json.loads(native.dumps(dataclasses.replace(trace))), document
        )
        # Consistently rename every known ID. The opaque highlight still
        # points to the old ID, so even this edit needs permission.
        changed = []
        for old in trace.steps:
            thread = old.threads[0]
            frame = thread.frames[0]
            names = {
                key: core.Reference("x")
                if isinstance(binding, core.Reference)
                else binding
                for key, binding in frame.locals.items()
            }
            new_frame = dataclasses.replace(frame, locals=names)
            changed.append(
                dataclasses.replace(
                    old,
                    threads=(dataclasses.replace(thread, frames=(new_frame,)),),
                    objects={"x": old.objects["o1"]} if old.objects else {},
                )
            )
        edited = dataclasses.replace(trace, steps=tuple(changed))
        self.assertEqual(
            trace_comparison.observations(edited),
            trace_comparison.observations(trace),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "trace.json"
            with self.assertRaises(native.UnsafeEditError):
                native.save(edited, path)
            self.assertFalse(path.exists())
            native.save(edited, path, discard_extensions=True)
            result = json.loads(path.read_bytes())
            self.assertEqual(result["version"], {"major": 1, "minor": 0})
            self.assertNotIn("extensions", result)
            self.assertNotIn("extensions", result["steps"][2])
            self.assertEqual(native.load(path), edited)
            with self.assertRaises(FileExistsError):
                native.save(trace, path)
            self.assertEqual(json.loads(path.read_bytes()), result)

    def test_malformed_native(self) -> None:
        """Rejects corrupt known records without trying another format."""
        for keys, replacement in (
            (("steps", 2, "objects"), {}),
            (("steps", 2, "visible_chunks", "stdout"), 3),
            (("steps", 2, "visible_chunks", "stdout"), True),
            (("steps", 1, "visible_chunks", "stdout"), 2),
            (("steps", 2, "input", "position"), 2.0),
            (("steps", 2, "objects", "o1", "reason"), None),
            (("steps", 1, "objects", "o1", "elements", 0, "value"), 10),
            (("steps", 1, "objects", "o1", "elements", 0, "value"), "1_0"),
            (("steps", 2, "threads"), ""),
            (("steps", 2, "extensions"), []),
            (("streams", "stderr", "truncated"), 1),
            (("capture", "final_input"), {"kind": "unknown", "position": 0}),
            (("capture", "completeness"), "complete"),
            (("guest_outcome", "kind"), "deadline"),
            (("version", "major"), True),
            (("version", "minor"), -1),
            (("required_features",), {}),
            (("language",), "python"),
        ):
            with self.subTest(keys=keys, value=replacement):
                doc = json.loads(_EXAMPLE.read_bytes())
                target = doc
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = replacement
                with self.assertRaises(ValueError) as caught:
                    native.loads(json.dumps(doc))
                self.assertNotIsInstance(
                    caught.exception, native.UnknownFormatError
                )
        with self.assertRaisesRegex(ValueError, "Dangling reference"):
            doc = json.loads(_EXAMPLE.read_bytes())
            doc["steps"][2]["objects"].clear()
            native.loads(json.dumps(doc))

    def test_invalid_json(self) -> None:
        """Detects duplicates at any depth, non-JSON numbers and bad bytes."""
        text = _EXAMPLE.read_text(encoding="utf-8")
        for corrupt in (
            text.replace('"minor": 0', '"minor": 0, "minor": 0'),
            text.replace('"format":', '"format": null, "format":'),
            text.replace('"id": "o1"', '"id":"o1","id":"o1"'),
            text.replace('"minor": 0', '"minor": NaN'),
            text + "{}",
            text.encode("utf-16"),
            b"\xff",
        ):
            with self.assertRaises(ValueError):
                native.loads(corrupt)

    def test_recognition(self) -> None:
        """Prevents fallback even if a native file resembles Java JSON."""
        with self.assertRaises(native.UnknownFormatError):
            native.loads('{"trace":[]}')
        for major, features in ((2, []), (1, ["future.required"])):
            doc = json.loads(_EXAMPLE.read_bytes())
            doc["version"]["major"] = major
            doc["required_features"] = features
            doc["trace"] = []
            with self.assertRaises(native.UnsupportedTraceError):
                native.loads(json.dumps(doc))

    def test_extensions_are_scoped_to_records(self) -> None:
        """Preserves 1.0 extensions without reserving a guest variable name."""
        doc = json.loads(_EXAMPLE.read_bytes())
        names = doc["steps"][2]["threads"][0]["frames"][0]["locals"]
        names["extensions"] = {"kind": "ref", "id": "o1"}
        names["a"]["extensions"] = {"example.org/source": {"line": 5}}
        trace = native.loads(json.dumps(doc))
        self.assertEqual(
            trace.snapshot(3).threads[0].frames[0].locals["extensions"],
            core.Reference("o1"),
        )
        self.assertEqual(json.loads(native.dumps(trace)), doc)
        with self.assertRaises(native.UnsafeEditError):
            native.dumps(dataclasses.replace(trace, stop_reason="cancelled"))
        doc["provenance"]["extensions"] = {
            "example.org/compiler": {"args": ["-g"]}
        }
        self.assertEqual(
            json.loads(native.dumps(native.loads(json.dumps(doc)))), doc
        )

    def test_interruptions_in_both_directions(self) -> None:
        """Checks step and trace observations across every interruption."""
        for reason in ("cancelled", "deadline", "tracer_failure"):
            for kind in ("unknown", "exact", "upper_bound"):
                for outcome in ("success", "unknown", "uncaught_exception"):
                    with self.subTest(
                        reason=reason, kind=kind, outcome=outcome
                    ):
                        cursor: dict[str, object] = {"kind": kind}
                        if kind != "unknown":
                            cursor.update(position=5, unit="byte")
                        doc = json.loads(_EXAMPLE.read_bytes())
                        doc["capture"].update(
                            stop_reason=reason, final_input=cursor
                        )
                        doc["guest_outcome"] = {"kind": outcome}
                        trace = native.loads(json.dumps(doc))
                        self.assertEqual(trace.stop_reason, reason)
                        self.assertEqual(trace.guest_outcome.kind, outcome)
                        self.assertEqual(trace.final_input.kind, kind)
                        self.assertEqual(trace.output("stdout", 3), "A")
                        self.assertEqual(trace.output("stdout"), "AB")
                        self.assertFalse(trace.cache_eligible)
                        self.assertEqual(
                            trace.render_decision(),
                            core.RenderDecision.NEEDS_PERMISSION,
                        )
                        encoded = json.loads(native.dumps(trace))
                        self.assertEqual(encoded["capture"], doc["capture"])
                        self.assertEqual(
                            encoded["guest_outcome"], doc["guest_outcome"]
                        )
                        self.assertEqual(encoded["streams"], doc["streams"])
                        self.assertEqual(
                            encoded["steps"][2]["visible_chunks"],
                            {"stdout": 1, "stderr": 0},
                        )
                        self.assertEqual(
                            encoded["steps"][2]["input"],
                            {"kind": "exact", "position": 2, "unit": "byte"},
                        )
