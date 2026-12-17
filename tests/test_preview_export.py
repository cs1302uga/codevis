"""Checks direct and saved Java envelopes without a JDK or guest."""

import json
import pathlib
import tempfile
import unittest
from typing import cast
from unittest import mock

import codevis_core as core
import codevis_tracer_java as tracer
from codevis_core import java, native

import codevis

_FORMATS = ("modern", "pytutor")


def _job(reason: str | None = None) -> tracer.Result:
    """Builds two hits with aliases, a mutation and trailing output.

    Args:
        reason: Precise job limit, or None for a completed execution.

    Returns:
        A Java result with independently specified job measurements.
    """
    source = "class Demo {\n static void main() {\n  run();\n }\n}"
    bindings = {
        "a": ("declared", "int[]", True, ("ref", "9")),
        "b": ("declared", "Object", False, ("ref", "9")),
    }
    steps = tuple(
        tracer.Step(
            threads=(("1", (("7", "main", bindings, "Demo.java", 3),)),),
            objects={"9": ("array", "int[]", (("primitive", "int", index),))},
            statics={},
            input=("exact", 0, "utf16"),
            visible_chunks=(index, 0),
            cause=("line_step",),
            triggering_thread_id=None,
            thread_details=None,
        )
        for index in (0, 1)
    )
    capture = tracer.Capture(
        steps=steps,
        stdout=(("a", "�"), False),
        stderr=(("tail",), False),
        final_input=("exact", 0, "utf16"),
        completeness="incomplete" if reason else "complete",
        stop_reason="limit" if reason else None,
        provenance={"engine": "java"},
        multithread=False,
    )
    context = tracer.Context(
        selection="accumulated",
        limits={
            "timeout_ms": None,
            "max_snapshots": 2,
            "max_output_bytes": 128,
            "max_heap_objects": 10,
            "max_elements": 100,
            "max_trace_bytes": 512,
            "max_source_bytes": 1024,
            "max_source_files": 1,
            "max_snapshot_bytes": 512,
            "max_frames": 8,
            "max_threads": 4,
        },
        counters={
            "snapshotsCaptured": 2,
            "snapshotsRetained": 2,
            "retainedBytes": 480,
            "droppedSnapshots": int(reason is not None),
            "elapsedMillis": 42,
            "stdoutBytes": 2,
            "stderrBytes": 4,
        },
        args=("x",),
        code=source,
        sources={"Demo.java": source},
        entry_file="Demo.java",
        stdin="",
        class_path_error=None,
        uncaptured_output=None,
    )
    return tracer.Result(
        status="stopped" if reason else "completed",
        phase="trace",
        reason=reason,
        guest_outcome=("unknown" if reason else "success", None),
        guest_exit_code=None if reason else 0,
        diagnostics=("original",),
        label_quality=None,
        capture=capture,
        context=context,
    )


class SavedExport(unittest.TestCase):
    """Exercises saved Java jobs through the integrated package."""

    def test_recording(self) -> None:
        """Uses the saved steps and independent job facts for both writers."""
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch("subprocess.Popen", side_effect=AssertionError),
        ):
            for reason in (None, "snapshot_limit", "trace_limit"):
                path = pathlib.Path(folder, f"{reason}.json")
                result = _job(reason)
                receipt = codevis.save_java_trace(result, path)
                trace = java.adapt(cast(java.Result, result)).trace
                assert trace is not None
                self.assertEqual(path.read_bytes(), native.dumps(trace))
                self.assertEqual(core.load(path), trace)
                for name in _FORMATS:
                    with self.subTest(reason=reason, format=name):
                        encoded = codevis.export_java(
                            path, receipt=receipt, format=name
                        )
                        self.assertEqual(
                            encoded, tracer.dumps(result, format=name)
                        )
                        document = json.loads(encoded)
                        self.assertEqual(document["stopReason"], reason)
                        self.assertEqual(document["complete"], reason is None)
                        self.assertEqual(document["stdout"], "a�")
                        self.assertEqual(document["stderr"], "tail")
                        self.assertEqual(document["args"], ["x"])
                        self.assertEqual(document["limits"]["snapshots"], 2)
                        self.assertEqual(document["diagnostics"], ["original"])
                        counts = document["counters"]
                        self.assertEqual(counts["stdoutBytes"], 2)
                        self.assertEqual(counts["elapsedMillis"], 42)
                        self.assertEqual(counts["snapshotsRetained"], 2)
                        key = "steps" if name == "modern" else "trace"
                        rows = document["trace"][key]
                        self.assertEqual([s["stdout"] for s in rows], ["", "a"])
                        self.assertEqual([s["stderr"] for s in rows], ["", ""])
                        for index, row in enumerate(rows):
                            if name == "modern":
                                self.assertEqual(row["step"], index + 1)
                                self.assertEqual(
                                    row["cause"], {"kind": "line_step"}
                                )
                                frame = row["callStack"][0]
                                self.assertEqual(frame["callId"], 7)
                                self.assertEqual(
                                    [
                                        local["value"]
                                        for local in frame["locals"]
                                    ],
                                    [{"ref": 9}, {"ref": 9}],
                                )
                                self.assertEqual(
                                    row["heap"]["9"]["elements"], [index]
                                )
                            else:
                                frame = row["stack_to_render"][0]
                                self.assertEqual(frame["frame_id"], 7)
                                self.assertEqual(
                                    frame["encoded_locals"],
                                    {"a": ["REF", 9], "b": ["REF", 9]},
                                )
                                self.assertEqual(
                                    row["heap"]["9"], ["LIST", index]
                                )

    def test_distinct_executions(self) -> None:
        """Identical trace bytes cannot transfer measurements between jobs."""
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch("subprocess.Popen", side_effect=AssertionError),
        ):
            first = pathlib.Path(folder, "first")
            second = pathlib.Path(folder, "second")
            original = _job("snapshot_limit")
            other = _job("trace_limit")._replace(diagnostics=("other",))
            other.context.counters.update(stdoutBytes=4, elapsedMillis=13)
            first_receipt = codevis.save_java_trace(original, first)
            second_receipt = codevis.save_java_trace(other, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            original.context.counters.clear()
            assert original.capture
            original.capture.steps[0].objects.clear()
            for name in _FORMATS:
                for (
                    path,
                    receipt,
                    raw_bytes,
                    elapsed_ms,
                    reason,
                    diagnostic,
                ) in (
                    (first, first_receipt, 2, 42, "snapshot_limit", "original"),
                    (second, second_receipt, 4, 13, "trace_limit", "other"),
                ):
                    document = json.loads(
                        codevis.export_java(path, receipt=receipt, format=name)
                    )
                    self.assertEqual(document["stopReason"], reason)
                    self.assertEqual(document["diagnostics"], [diagnostic])
                    self.assertEqual(
                        document["counters"]["stdoutBytes"], raw_bytes
                    )
                    self.assertEqual(
                        document["counters"]["elapsedMillis"], elapsed_ms
                    )
                with self.assertRaisesRegex(tracer.ExportError, "different"):
                    codevis.export_java(
                        second, receipt=first_receipt, format=name
                    )
            second.replace(first)
            with self.assertRaisesRegex(tracer.ExportError, "different"):
                codevis.export_java(
                    first, receipt=first_receipt, format="modern"
                )

    def test_missing_or_edited(self) -> None:
        """Rejects absent and stale facts without writing a recovery copy."""
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch("subprocess.Popen", side_effect=AssertionError),
        ):
            path = pathlib.Path(folder, "saved")
            result = _job("trace_limit")
            del result.context.counters["elapsedMillis"]
            receipt = codevis.save_java_trace(result, path)
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                codevis.save_java_trace(_job(), path)
            for name in _FORMATS:
                with self.assertRaisesRegex(tracer.ExportError, "receipt"):
                    codevis.export_java(path, format=name)
                with self.assertRaisesRegex(
                    tracer.ExportError, "elapsedMillis"
                ):
                    codevis.export_java(path, format=name, receipt=receipt)
            self.assertEqual(path.read_bytes(), original)
            edited = json.loads(original)
            edited["steps"].pop()
            path.write_text(json.dumps(edited), encoding="utf-8")
            before = path.read_bytes()
            for name in _FORMATS:
                with self.assertRaisesRegex(tracer.ExportError, "Edited"):
                    codevis.export_java(path, format=name, receipt=receipt)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_failed_save(self) -> None:
        """A failed publication leaves neither a partial trace nor a stage."""
        with tempfile.TemporaryDirectory() as folder:
            target = pathlib.Path(folder, "trace")
            with (
                mock.patch("os.link", side_effect=PermissionError),
                self.assertRaises(PermissionError),
            ):
                codevis.save_java_trace(_job(), target)
            self.assertEqual(list(target.parent.iterdir()), [])

    def test_no_capture_or_no_steps(self) -> None:
        """Only a recording can be saved, even if it has no steps."""
        result = _job()
        assert result.capture
        missing = result._replace(
            status="failed",
            reason="compile_error",
            phase="compile",
            capture=None,
            guest_outcome=None,
            guest_exit_code=None,
        )
        result.context.counters.update(
            snapshotsCaptured=0, snapshotsRetained=0, retainedBytes=0
        )
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "missing")
            with self.assertRaisesRegex(tracer.ExportError, "No Java capture"):
                codevis.save_java_trace(missing, path)
            self.assertFalse(path.exists())
            for has_threads in (False, True):
                path = pathlib.Path(folder, str(has_threads))
                empty = result._replace(
                    capture=result.capture._replace(
                        steps=(), multithread=has_threads
                    )
                )
                receipt = codevis.save_java_trace(empty, path)
                for name in _FORMATS:
                    if name == "pytutor" and has_threads:
                        with self.assertRaisesRegex(
                            tracer.ExportError, "multithread"
                        ):
                            codevis.export_java(
                                path, format=name, receipt=receipt
                            )
                        continue
                    encoded = codevis.export_java(
                        path, format=name, receipt=receipt
                    )
                    self.assertEqual(encoded, tracer.dumps(empty, format=name))
                    document = json.loads(encoded)
                    key = "steps" if name == "modern" else "trace"
                    self.assertEqual(document["trace"][key], [])
                    self.assertEqual(document["stderr"], "tail")

    def test_thread_events(self) -> None:
        """Preserves the entry return and identifies an unknown second cause."""
        result = _job()
        assert result.capture
        first, last = (
            step._replace(
                triggering_thread_id="1",
                thread_details={"1": ("main", "RUNNABLE")},
            )
            for step in result.capture.steps
        )
        with tempfile.TemporaryDirectory() as folder:
            for cause in (("method_exit", "7", True), ("unknown",)):
                path = pathlib.Path(folder, cause[0])
                threaded = result._replace(
                    capture=result.capture._replace(
                        multithread=True,
                        steps=(first, last._replace(cause=cause)),
                    )
                )
                receipt = codevis.save_java_trace(threaded, path)
                if cause == ("unknown",):
                    for evidence in (receipt, None):
                        with self.assertRaisesRegex(
                            tracer.ExportError, "unknown cause at step 2"
                        ):
                            codevis.export_java(
                                path, format="modern", receipt=evidence
                            )
                else:
                    encoded = codevis.export_java(
                        path, format="modern", receipt=receipt
                    )
                    self.assertEqual(
                        encoded, tracer.dumps(threaded, format="modern")
                    )
                    row = json.loads(encoded)["trace"]["steps"][1]
                    self.assertEqual(row["event"], "main_exit")
                    self.assertEqual(row["triggeringThreadId"], 1)
                    self.assertEqual(row["threads"][0]["name"], "main")

    def test_collection_order(self) -> None:
        """Keeps map order and a back edge through a static field."""
        result = _job()
        assert result.capture
        for step in result.capture.steps:
            step.statics["Demo.m"] = ("declared", "Map", True, ("ref", "8"))
            step.objects.update(
                {
                    "8": (
                        "map",
                        "Map",
                        (
                            (("ref", "5"), ("ref", "9")),
                            (("ref", "3"), ("ref", "8")),
                        ),
                    ),
                    "5": ("string", "String", "z"),
                    "3": ("box", "Integer", 4),
                }
            )
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "map")
            receipt = codevis.save_java_trace(result, path)
            for name in _FORMATS:
                encoded = codevis.export_java(
                    path, format=name, receipt=receipt
                )
                self.assertEqual(
                    json.loads(encoded),
                    json.loads(tracer.dumps(result, format=name)),
                )
                payload = json.loads(encoded)["trace"]
                if name == "modern":
                    fields = payload["steps"][0]["heap"]["8"]["fields"]
                    self.assertEqual(
                        [(f["name"], f["value"]) for f in fields],
                        [
                            ("Reference[ref=5]", {"ref": 9}),
                            ("Reference[ref=3]", {"ref": 8}),
                        ],
                    )
                else:
                    self.assertEqual(
                        payload["trace"][0]["heap"]["8"],
                        [
                            "DICT",
                            [["REF", 5], ["REF", 9]],
                            [["REF", 3], ["REF", 8]],
                        ],
                    )

    def test_bounded_input(self) -> None:
        """A positive byte bound cannot become an exact text prefix."""
        result = _job()
        assert result.capture
        first, second = result.capture.steps
        bound = ("upper_bound", 3, "byte")
        result = result._replace(
            context=result.context._replace(stdin="ABC"),
            capture=result.capture._replace(
                steps=(first, second._replace(input=bound)), final_input=bound
            ),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "bounded")
            receipt = codevis.save_java_trace(result, path)
            for name in _FORMATS:
                with self.assertRaisesRegex(
                    tracer.ExportError, "step 2.*UTF-16"
                ):
                    codevis.export_java(path, format=name, receipt=receipt)
            self.assertEqual(
                core.load(path).final_input, core.InputCursor(*bound)
            )
