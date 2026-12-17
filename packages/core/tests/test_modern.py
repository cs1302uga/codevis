"""Checks modern import against archived traces and handwritten observations."""

import json
import pathlib
import tempfile
import unittest
from collections.abc import Mapping

import codevis_core as core
import trace_comparison
from codevis_core import java, native

_FIXTURES = (
    pathlib.Path(__file__).resolve().parents[3]
    / "legacy/cs1302-pycodevis/tests/fixtures"
)
_PERSON = _FIXTURES / "modern_person_087ff44.json"
_COMPLEX = _FIXTURES / "modern_complex_087ff44.json"
_NATIVE = pathlib.Path(__file__).with_name("interrupted.json")


def _step(*variables: dict, line: int = 1) -> dict:
    """Builds a small single-stack observation without a format header.

    Args:
        *variables: Locals in observation order.
        line: One-based location of the active frame.

    Returns:
        A modern step suitable for independent variations.
    """
    return {
        "callStack": [
            {
                "callId": 0,
                "methodName": "main",
                "line": line,
                "locals": variables,
            }
        ],
        "heap": {},
    }


def _envelope() -> dict:
    """Builds an independent modern v1 job with two same-line observations.

    Returns:
        A completed recording with output beyond its last stop.
    """
    return {
        "format": "modern",
        "schemaVersion": 1,
        "phase": "trace",
        "status": "completed",
        "stopReason": None,
        "complete": True,
        "args": ["sample"],
        "stdout": "ab",
        "stderr": "tail",
        "diagnostics": [],
        "classPathError": None,
        "limits": {
            "timeoutMillis": 0,
            "snapshots": 3,
            "outputBytes": 10,
            "heapObjects": 10,
            "elements": 100,
            "traceBytes": 10000,
            "sourceBytes": 1000,
            "sourceFiles": 1,
            "snapshotBytes": 5000,
            "frames": 8,
            "threads": 2,
        },
        "counters": {
            "snapshotsCaptured": 3,
            "snapshotsRetained": 2,
            "retainedBytes": 820,
            "elapsedMillis": 32,
            "droppedSnapshots": 0,
            "stdoutBytes": 2,
            "stderrBytes": 4,
            "guestExitCode": 0,
        },
        "trace": {
            "format": "modern",
            "breakpoints": None,
            "args": ["sample"],
            "code": "class Main { static void main() {} }",
            "entryFile": "Main.java",
            "sources": {"Main.java": "class Main { static void main() {} }"},
            "stdin": "",
            "steps": [
                dict(
                    _step(),
                    step=1,
                    stdout="",
                    stderr="",
                    event="step_line",
                    cause={"kind": "line_step"},
                ),
                dict(
                    _step(),
                    step=2,
                    stdout="a",
                    stderr="t",
                    event="step_line",
                    cause={"kind": "method_exit", "callId": 0, "isEntry": True},
                ),
            ],
        },
    }


class ModernTest(unittest.TestCase):
    """Reads existing modern data with the isolated core distribution."""

    def _assert_refusal(self, doc: dict, message: str) -> None:
        """Checks both loading APIs and selectors without changing the input.

        Args:
            doc: Ordinary modern document that must fail validation.
            message: Expected diagnostic pattern.
        """
        modern_bytes = json.dumps(doc).encode()
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "input.json"
            path.write_bytes(modern_bytes)
            for fmt in (None, "modern"):
                with (
                    self.subTest(format=fmt, api="loads"),
                    self.assertRaisesRegex(ValueError, message),
                ):
                    core.loads(modern_bytes, format=fmt)
                with self.subTest(format=fmt, api="load"):
                    with self.assertRaisesRegex(ValueError, message):
                        core.load(path, format=fmt)
                    self.assertEqual(path.read_bytes(), modern_bytes)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_envelope(self) -> None:
        """Retains stream tails and observed causes through native reload."""
        doc = _envelope()
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "result.json")
            path.write_text(json.dumps(doc), encoding="utf-8")
            trace = core.load(path)
            self.assertEqual(
                core.loads(path.read_bytes(), format="modern"), trace
            )
        self.assertEqual(trace.completeness, "complete")
        self.assertIsNone(trace.stop_reason)
        self.assertEqual(
            trace.guest_outcome, core.GuestOutcome("success", exit_code=0)
        )
        self.assertEqual(trace.snapshot(1).cause, ("line_step",))
        self.assertEqual(trace.snapshot(2).cause, ("method_exit", "0", True))
        self.assertEqual(trace.output("stdout", 1), "")
        self.assertEqual(trace.output("stdout", 2), "a")
        self.assertEqual(trace.output("stderr", 2), "t")
        self.assertEqual(trace.output("stdout"), "ab")
        self.assertEqual(trace.output("stderr"), "tail")
        self.assertEqual(native.loads(native.dumps(trace)), trace)
        self.assertEqual(trace.render_decision(), core.RenderDecision.RENDER)

    def test_interrupted_envelope(self) -> None:
        """A stop stays incomplete even when a launcher returned a code."""
        for reason, stop in (
            ("snapshot_limit", "limit"),
            ("timeout", "deadline"),
            ("output_limit", "limit"),
            ("cancelled", "cancelled"),
            ("tracer_error", "tracer_failure"),
        ):
            with self.subTest(reason=reason):
                doc = _envelope()
                doc.update(
                    status="failed" if reason == "tracer_error" else "stopped",
                    complete=False,
                    stopReason=reason,
                )
                doc["counters"]["guestExitCode"] = -9
                if reason == "output_limit":
                    doc["limits"]["outputBytes"] = 4
                trace = core.loads(json.dumps(doc))
                self.assertEqual(trace.completeness, "incomplete")
                self.assertEqual(trace.stop_reason, stop)
                self.assertEqual(trace.guest_outcome, core.GuestOutcome())
                self.assertEqual(trace.output("stderr"), "tail")
                self.assertEqual(
                    trace.stderr.truncated, reason == "output_limit"
                )
                self.assertFalse(trace.stdout.truncated)
                self.assertEqual(
                    trace.render_decision(),
                    core.RenderDecision.NEEDS_PERMISSION,
                )
                self.assertEqual(
                    trace.render_decision(allow_incomplete=True),
                    core.RenderDecision.MARKED,
                )
                self.assertEqual(native.loads(native.dumps(trace)), trace)

    def test_output_limit(self) -> None:
        """Filling the budget does not establish which stream was cut off."""
        doc = _envelope()
        doc["limits"]["outputBytes"] = 4
        doc["stdout"] = "abcd"
        doc["counters"]["stdoutBytes"] = 4
        trace = core.loads(json.dumps(doc))
        self.assertFalse(trace.stdout.truncated)
        self.assertFalse(trace.stderr.truncated)
        doc.update(status="stopped", complete=False, stopReason="output_limit")
        self._assert_refusal(doc, "truncated output")
        del doc["counters"]["stderrBytes"]
        self._assert_refusal(doc, "truncated output")
        doc["stderr"] = "t"
        doc["counters"]["stderrBytes"] = 1
        trace = core.loads(json.dumps(doc))
        self.assertTrue(trace.stdout.truncated)
        self.assertFalse(trace.stderr.truncated)

    def test_thread_envelope(self) -> None:
        """An envelope cannot bypass the single-stack reader."""
        doc = _envelope()
        doc["trace"]["steps"][0]["threads"] = []
        with self.assertRaises(native.UnsupportedTraceError):
            core.loads(json.dumps(doc))

    def test_failed_envelope(self) -> None:
        """Distinguishes observed failures from an unobserved exit."""
        for reason, code, kind in (
            ("guest_exception", 0, "uncaught_exception"),
            ("guest_exit", 3, "nonzero_exit"),
            ("guest_exit", None, "unknown"),
        ):
            doc = _envelope()
            doc.update(status="failed", complete=False, stopReason=reason)
            doc["diagnostics"] = ["unrelated analysis notice"]
            if code is None:
                del doc["counters"]["guestExitCode"]
            else:
                doc["counters"]["guestExitCode"] = code
            trace = core.loads(json.dumps(doc))
            self.assertEqual(
                trace.guest_outcome, core.GuestOutcome(kind, exit_code=code)
            )
            self.assertEqual(
                trace.render_decision(), core.RenderDecision.NEEDS_PERMISSION
            )
            self.assertFalse(trace.cache_eligible)

    def test_empty_envelope(self) -> None:
        """Keeps final output on a miss and never invents a recording."""
        doc = _envelope()
        doc["trace"]["steps"] = []
        doc["counters"].update(
            snapshotsCaptured=0, snapshotsRetained=0, retainedBytes=0
        )
        trace = core.loads(json.dumps(doc))
        self.assertEqual(trace.steps, ())
        self.assertEqual(trace.output("stdout"), "ab")
        self.assertEqual(trace.render_decision(), core.RenderDecision.NO_STEPS)
        doc.update(
            status="failed",
            phase="compile",
            stopReason="compile_error",
            complete=False,
            trace=None,
        )
        self._assert_refusal(doc, "no recording")

    def test_older_envelope(self) -> None:
        """Historic events alone cannot prove a method return."""
        doc = _envelope()
        doc["phase"] = "serialize"
        for step in doc["trace"]["steps"]:
            del step["cause"]
        trace = core.loads(json.dumps(doc))
        self.assertEqual(trace.provenance["phase"], "serialize")
        self.assertEqual(trace.snapshot(2).cause, ("unknown",))
        self.assertEqual(trace.completeness, "complete")
        bare = core.loads(json.dumps(_envelope()["trace"]))
        self.assertEqual(bare.completeness, "unknown")
        self.assertEqual(bare.snapshot(2).cause, ("unknown",))

    def test_damaged_envelope(self) -> None:
        """Fails closed on conflicts, partial evidence and malformed causes."""
        for change, message in (
            ({"schemaVersion": True}, "version"),
            ({"schemaVersion": 2}, "version"),
            ({"complete": False}, "complete"),
            ({"status": "stopped"}, "status|complete"),
            ({"stopReason": "timeout"}, "stopReason"),
            ({"phase": "source"}, "phase"),
            ({"stdout": "changed"}, "stdout"),
            ({"stderr": 1}, "stderr"),
            ({"steps": [_step()]}, "Conflicting"),
            ({"capture": {}}, "Conflicting"),
        ):
            with self.subTest(change=change):
                self._assert_refusal(_envelope() | change, message)
        for field in ("schemaVersion", "complete", "trace", "status", "stdout"):
            doc = _envelope()
            del doc[field]
            self._assert_refusal(doc, field)
        for change in (
            {"kind": "line_step", "callId": 0},
            {"kind": "method_exit", "callId": 0, "isEntry": 1},
            {"kind": "method_exit", "callId": False, "isEntry": True},
            {"kind": "other"},
        ):
            doc = _envelope()
            doc["trace"]["steps"][1]["cause"] = change
            self._assert_refusal(doc, "cause")
        doc = _envelope()
        del doc["trace"]["steps"][1]["cause"]
        self._assert_refusal(doc, "cause")
        doc = _envelope()
        doc["trace"]["breakpoints"] = {}
        self._assert_refusal(doc, "breakpoints")
        for change in ({"format": "pytutor"}, {"trace": []}, {"streams": {}}):
            doc = _envelope()
            doc["trace"].update(change)
            self._assert_refusal(doc, "Conflicting")
        doc = _envelope()
        doc["trace"]["steps"][1]["step"] = 3
        self._assert_refusal(doc, "step number")
        doc = _envelope()
        del doc["trace"]["steps"][1]["stdout"]
        self._assert_refusal(doc, "prefix")
        for change, field in (
            ({"snapshotsRetained": 1}, "snapshotsRetained"),
            ({"snapshotsCaptured": 1}, "snapshotsCaptured"),
            ({"guestExitCode": 3}, "exit code"),
            ({"stdoutBytes": False}, "stdoutBytes"),
        ):
            doc = _envelope()
            doc["counters"].update(change)
            self._assert_refusal(doc, field)

    def test_person(self) -> None:
        """Follows constructor state, aliasing and the last printed line."""
        trace = core.load(_PERSON)
        self.assertEqual(len(trace.steps), 7)
        self.assertEqual(trace.provenance["entryFile"], "Main.java")
        self.assertEqual(trace.completeness, "unknown")
        self.assertEqual(trace.guest_outcome, core.GuestOutcome())
        self.assertFalse(trace.cache_eligible)
        step = trace.snapshot(2)
        outer, inner = step.threads[0].frames
        self.assertEqual((outer.method, outer.line), ("main", 5))
        self.assertEqual(
            (inner.method, inner.file, inner.line), ("<init>", "Main.java", 3)
        )
        self.assertEqual(list(inner.locals), ["this", "name", "age"])
        person = inner.locals["this"]
        self.assertEqual(
            step.resolve(person).contents,
            {"name": java.Null("String"), "age": java.Primitive("int", 0)},
        )
        final = trace.snapshot(7)
        local = final.threads[0].frames[0].locals
        self.assertEqual(list(local), ["alice", "greeting", "nums"])
        self.assertEqual(person, local["alice"])
        self.assertEqual(
            final.threads[0].frames[0].declarations["alice"],
            java.Declaration("Person", False),
        )
        self.assertEqual(final.resolve(person).type_name, "Main$Person")
        self.assertEqual(
            final.resolve(person).declarations["age"],
            java.Declaration("int", True),
        )
        fields = final.resolve(person).contents
        assert isinstance(fields, Mapping)
        self.assertEqual(list(fields), ["name", "age"])
        self.assertEqual(fields["age"], java.Primitive("int", 42))
        self.assertTrue(final.aliases(fields["name"], local["greeting"]))
        self.assertEqual(
            final.resolve(fields["name"]).contents, java.String("Alice")
        )
        self.assertEqual(
            final.resolve(local["nums"]).contents,
            tuple(java.Primitive("int", n) for n in (1, 2, 3)),
        )
        self.assertEqual(trace.output("stdout", 5), "")
        self.assertEqual(trace.output("stdout", 6), "Alice3\n")
        self.assertEqual(trace.output("stdout"), "Alice3\n")

    def test_complex(self) -> None:
        """Checks aliases, cycles, array order and special values."""
        trace = core.load(_COMPLEX, format="modern")
        step = trace.snapshot(1)
        local = step.threads[0].frames[0].locals
        self.assertEqual(
            list(step.statics),
            [
                "Demo.FAVORITE",
                "Demo$Color.RED",
                "Demo$Color.GREEN",
                "Demo$Color.customCount",
                "Demo$Color.$VALUES",
            ],
        )
        self.assertEqual(
            step.declarations["Demo.FAVORITE"],
            java.Declaration("Demo$Color", True),
        )
        self.assertTrue(step.aliases(step.statics["Demo.FAVORITE"], local["c"]))
        for left, right in (("a", "b"), ("b", "a")):
            node = step.resolve(local[left]).contents
            assert isinstance(node, Mapping)
            self.assertTrue(step.aliases(node["next"], local[right]))
        rows = step.resolve(local["grid"]).contents
        assert isinstance(rows, tuple)
        self.assertEqual(
            [step.resolve(row).contents for row in rows],
            [
                (java.Primitive("int", 1), java.Primitive("int", 2)),
                (java.Primitive("int", 3), java.Primitive("int", 4)),
            ],
        )
        scores = step.resolve(local["scores"]).contents
        assert isinstance(scores, Mapping)
        self.assertEqual(list(scores), ["Reference[ref=362]"])
        self.assertEqual(
            step.resolve(scores["Reference[ref=362]"]).contents,
            java.Primitive("int", 99),
        )
        self.assertEqual(step.objects["362"].contents, java.String("alice"))
        self.assertEqual(local["nul"], java.Primitive("char", "\0"))
        self.assertEqual(
            local["nan"], java.Primitive("double", "7ff8000000000000")
        )
        self.assertEqual(trace.output("stdout"), "RED21100NaN\n")

    def test_native_conversion(self) -> None:
        """Checks the scalar wire records independently before reloading."""
        for path in (_PERSON, _COMPLEX):
            trace = core.load(path)
            native_bytes = native.dumps(trace)
            objects = json.loads(native_bytes)["steps"][-1]["objects"]
            if path == _PERSON:
                self.assertEqual(
                    objects["89"],
                    {
                        "type": "String",
                        "kind": "string",
                        "value": "Alice",
                    },
                )
            else:
                self.assertEqual(
                    objects["348"],
                    {
                        "type": "Integer",
                        "kind": "box",
                        "value": {
                            "kind": "primitive",
                            "type": "int",
                            "value": "10",
                        },
                    },
                )
            self.assertEqual(
                trace_comparison.observations(core.loads(native_bytes)),
                trace_comparison.observations(trace),
            )

    def test_missing_observations(self) -> None:
        """Preserves unresolved handles, omissions and unobserved primitives."""
        step = _step(
            {"name": "a", "type": "Box", "value": {"ref": 9}},
            {"name": "b", "type": "Box", "value": {"ref": 9}},
            {"name": "c", "type": "Box"},
            {"name": "d", "type": "int", "value": None},
            {"name": "e", "type": "Box", "value": {"omitted": "depth"}},
            {"name": "f", "type": "Box", "value": {"ref": 7}},
            {"name": "g", "type": "Box", "value": {"unavailable": True}},
        )
        step["heap"]["7"] = {
            "kind": "omitted",
            "type": "Box",
            "reason": "limit",
        }
        trace = core.loads(json.dumps({"steps": [step]}))
        snapshot = trace.snapshot(1)
        local = snapshot.threads[0].frames[0].locals
        self.assertEqual(local["a"], core.UncertainReference("9"))
        with self.assertRaises(core.UncertainIdentityError):
            snapshot.aliases(local["a"], local["b"])
        self.assertEqual(local["c"], java.Null("Box"))
        self.assertIsNone(snapshot.threads[0].frames[0].declarations["c"].final)
        self.assertEqual(local["d"], core.Unavailable())
        self.assertEqual(local["e"], core.Omitted("depth"))
        self.assertEqual(
            snapshot.resolve(local["f"]).contents, core.Omitted("limit")
        )
        self.assertEqual(local["g"], core.Unavailable())
        self.assertEqual(
            trace_comparison.observations(core.loads(native.dumps(trace))),
            trace_comparison.observations(trace),
        )

    def test_group_order_and_streams(self) -> None:
        """Orders by step first and keeps cumulative output once."""
        line_ten, line_two = _step(line=10), _step(line=2)
        line_ten.update(step=1, stdout="A", stdinOffset=3)
        line_two.update(step=9, stdout="AB", stderr="Exception in thread main")
        doc = {
            "format": "modern",
            "breakpoints": {"2": [line_two], "10": line_ten},
        }
        trace = core.loads(json.dumps(doc))
        self.assertEqual(trace.snapshot(1).threads[0].frames[0].line, 10)
        self.assertEqual(trace.snapshot(1).input.kind, "upper_bound")
        self.assertEqual(trace.snapshot(1).input.position, 3)
        self.assertEqual(trace.final_input.kind, "unknown")
        self.assertEqual(trace.output("stdout", 1), "A")
        self.assertEqual(trace.output("stdout"), "AB")
        self.assertEqual(trace.output("stderr", 1), "")
        self.assertEqual(trace.output("stderr"), "Exception in thread main")
        self.assertEqual(trace.guest_outcome.kind, "unknown")

    def test_one_nonempty_group(self) -> None:
        """Keeps same-line hits in recorded order beside empty groups."""
        first = _step(line=7) | {"stdout": "A"}
        last = _step(line=7) | {"stdout": "AB"}
        for hits in ([first, last], [last | {"step": 8}, first | {"step": 3}]):
            groups = {"5": [], "A.java:7": hits}
            trace = core.loads(json.dumps({"breakpoints": groups}))
            self.assertEqual(trace.output("stdout", 1), "A")
            self.assertEqual(trace.output("stdout", 2), "AB")
        empty = core.loads('{"breakpoints":{"5":[],"7":[]}}')
        self.assertEqual(empty.steps, ())

    def test_missing_group_order(self) -> None:
        """Requires shared order before comparing streams or call lifetimes."""
        line_five = _step(line=5)
        line_five["stdout"] = "AB"
        line_five["callStack"][0]["methodName"] = "<clinit>"
        line_seven = _step(line=7) | {"stdout": "A"}
        for first, last in (
            (line_five, line_seven),
            (line_five | {"step": 1}, line_seven),
            (line_five | {"step": 1}, line_seven | {"step": 1}),
        ):
            groups = {"5": [first], "B.java:7": last}
            for order in (groups, dict(reversed(groups.items()))):
                with self.subTest(groups=order):
                    self._assert_refusal(
                        {"breakpoints": order},
                        "does not record execution order across groups",
                    )

    def test_invalid_group_data(self) -> None:
        """Distinguishes invalid data and local repeats from missing order."""
        hit = _step() | {"step": 1}
        for number in (None, False, True, 0, -1, 1.5, "1"):
            groups = {"1": _step() | {"step": number}, "2": _step()}
            with (
                self.subTest(number=number),
                self.assertRaisesRegex(
                    ValueError, "Invalid modern step number"
                ),
            ):
                core.loads(json.dumps({"breakpoints": groups}))
        for groups, message in (
            ({"1": [hit, hit], "2": hit}, "must increase"),
            ({"1": [hit, hit], "2": _step()}, "must increase"),
            ({"bad": [], "1": hit}, "Invalid breakpoint line"),
            ({"1": hit, "2": None}, "Expected a JSON object"),
        ):
            with (
                self.subTest(groups=groups),
                self.assertRaisesRegex(ValueError, message),
            ):
                core.loads(json.dumps({"breakpoints": groups}))

    def test_initializer_conflict(self) -> None:
        """Names the root calls and their positions despite gaps and nesting."""
        init = {"methodName": "<clinit>", "callId": 7}
        inner = {"methodName": "main", "callId": 0}
        outer = {"methodName": "main", "callId": "7"}
        steps = [
            {"step": 2, "callStack": []},
            {"step": 11, "callStack": [init]},
            {"step": 19, "callStack": [init, inner]},
            {"step": 31, "callStack": [outer]},
        ]
        self._assert_refusal(
            {"steps": steps},
            "At step 4, main reuses call ID '7' from <clinit> at step 2",
        )

    def test_other_conflicts(self) -> None:
        """Preserves the first conflict and any prior decoding error."""
        init = _step()
        init["callStack"][0]["methodName"] = "<clinit>"
        worker = _step()
        worker["callStack"][0]["methodName"] = "run"
        for steps in (
            [init, worker, _step()],
            [init, {"callStack": []}, init, _step()],
        ):
            with self.assertRaisesRegex(ValueError, "Reused invocation ID '0'"):
                core.loads(json.dumps({"steps": steps}))
        with self.assertRaises(native.UnsupportedTraceError):
            core.loads(json.dumps({"steps": [init, _step(), {"threads": []}]}))

    def test_receiver_and_location(self) -> None:
        """Checks the top call's location and repeated receiver."""
        step = _step({"name": "this", "type": "Box", "value": {"ref": 7}})
        step.update(file="Box.java", line=15)
        frame = step["callStack"][0]
        del frame["line"]
        frame["this"] = {"ref": 7}
        step["heap"]["7"] = {"kind": "object", "type": "Box", "fields": []}
        trace = core.loads(json.dumps({"steps": [step]}))
        call = trace.snapshot(1).threads[0].frames[0]
        self.assertEqual((call.file, call.line), ("Box.java", 15))
        self.assertEqual(call.locals, {"this": core.Reference("7")})
        frame["this"] = {"ref": 8}
        with self.assertRaisesRegex(ValueError, "receiver"):
            core.loads(json.dumps({"steps": [step]}))

    def test_invalid_box_or_declaration(self) -> None:
        """Native conversion rejects false wrapper types and bad modifiers."""
        document = json.loads(native.dumps(core.load(_COMPLEX)))
        step = document["steps"][0]
        box = step["objects"]["348"]
        box["type"] = "Double"
        with self.assertRaisesRegex(ValueError, "wrapper"):
            core.loads(json.dumps(document))
        box["type"] = "Integer"
        step["statics"]["Demo.FAVORITE"]["declaration"]["final"] = 1
        with self.assertRaisesRegex(ValueError, "final"):
            core.loads(json.dumps(document))

    def test_refuse_corrupt_observations(self) -> None:
        """Rejects contradictory IDs, duplicate names and invalid streams."""
        var = {"name": "i", "type": "int", "value": 2}
        for steps in (
            [_step(var, var)],
            [_step({**var, "value": True})],
            [_step({**var, "value": {"ref": 4}})],
            [_step({**var, "type": "Box", "value": {"ref": False}})],
            [
                _step()
                | {
                    "heap": {
                        "1": {
                            "id": 2,
                            "type": "Box",
                            "kind": "object",
                            "fields": [],
                        }
                    }
                }
            ],
            [
                _step()
                | {
                    "heap": {
                        "1": {
                            "type": "Integer",
                            "kind": "box",
                            "value": 1,
                            "fields": [],
                        }
                    }
                }
            ],
            [_step() | {"step": 2}, _step() | {"step": 1}],
            [_step() | {"stdout": "A"}, _step() | {"stdout": "B"}],
            [_step() | {"callStack": None}],
            [_step() | {"line": 0}],
            [{}],
        ):
            with (
                self.subTest(steps=steps),
                self.assertRaises(ValueError) as err,
            ):
                core.loads(json.dumps({"format": "modern", "steps": steps}))
            self.assertNotIsInstance(err.exception, native.UnknownFormatError)


class TraceRoutingTest(unittest.TestCase):
    """Checks explicit selection and recognition without reader retries."""

    def test_explicit_selection(self) -> None:
        """Honors explicit selections and refuses conflicts."""
        self.assertEqual(
            core.load(_NATIVE, format="codevis"), native.load(_NATIVE)
        )
        with self.assertRaises(ValueError):
            core.load(_NATIVE, format="modern")
        with self.assertRaises(native.UnknownFormatError):
            core.load(_PERSON, format="codevis")
        for raw in ("{}", '{"trace":[]}', '{"format":"other","steps":[]}'):
            with self.assertRaises(native.UnknownFormatError):
                core.loads(raw)

    def test_ambiguous_document(self) -> None:
        """Rejects competing representations and repeated keys."""
        for extra in ({"trace": []}, {"breakpoints": {}}, {"streams": {}}):
            with self.assertRaises(core.AmbiguousFormatError):
                core.loads(json.dumps({"steps": [_step()], **extra}))
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            core.loads('{"format":"modern","steps":[],"steps":[]}')

    def test_no_fallback(self) -> None:
        """Keeps recognized native failures even with valid modern steps."""
        doc = json.loads(_PERSON.read_bytes())
        doc.update(
            format="codevis.trace",
            version={"major": 1, "minor": 0},
            required_features=["future.required"],
        )
        with self.assertRaises(native.UnsupportedTraceError):
            core.loads(json.dumps(doc))
        doc["required_features"] = []
        with self.assertRaises(ValueError) as err:
            core.loads(json.dumps(doc))
        self.assertNotIsInstance(err.exception, native.UnknownFormatError)
