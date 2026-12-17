"""Checks direct and saved Java envelopes without a JDK or guest."""

import contextlib
import dataclasses
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from typing import cast
from unittest import mock

import codevis_core as core
import codevis_tracer_java as tracer
from codevis_core import java, native

import codevis
from codevis import _cache, _jobs, _standalone, cli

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


def _threaded_job(cause: tuple) -> tracer.Result:
    """Builds a two-step multithread recording with a known first cause.

    Args:
        cause: Event evidence for the second step.

    Returns:
        A completed job with the main thread as trigger at both stops.
    """
    result = _job()
    assert result.capture
    first, last = (
        step._replace(
            triggering_thread_id="1",
            thread_details={"1": ("main", "RUNNABLE")},
        )
        for step in result.capture.steps
    )
    return result._replace(
        capture=result.capture._replace(
            multithread=True, steps=(first, last._replace(cause=cause))
        )
    )


class FreshExport(unittest.TestCase):
    """Runs the CLI with an independent standalone result and no JDK."""

    def _run(
        self, result: tracer.Result, *options: str, command: str = "trace"
    ) -> tuple[int, bytes, str, tracer.Job]:
        """Checks that delivery uses exactly one submitted Java job.

        Args:
            result: Supplied job observations.
            *options: Output and execution options.
            command: CLI operation.

        Returns:
            Status, primary bytes, notices and the submitted request.
        """
        argv = [
            "codevis",
            command,
            "Demo.java",
            "--no-source-discovery",
            "--stdin",
            "-",
            *options,
            "--",
            "x",
        ]
        output = io.BytesIO()
        notices = io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(b"abc"))
            ),
            contextlib.redirect_stdout(io.TextIOWrapper(output)),
            contextlib.redirect_stderr(notices),
            mock.patch("subprocess.Popen", side_effect=AssertionError),
            mock.patch.object(tracer, "Session") as session,
        ):
            submit = session.return_value.__enter__.return_value.trace
            submit.return_value = result
            status = cli.main(tracer=_standalone.trace)
            submit.assert_called_once()
            session.return_value.__exit__.assert_called_once()
            return (
                status,
                output.getvalue(),
                notices.getvalue(),
                submit.call_args.args[0],
            )

    def test_standalone_limits(self) -> None:
        """Each CLI zero disables only its own limit for both commands."""
        result = _job()
        names = tuple(result.context.limits)
        self.assertEqual(len(names), 11)
        defaults = codevis.TraceOptions()
        expected = {name: getattr(defaults, name) for name in names}
        for command in ("trace", "visualize"):
            for name in names:
                flag = "--" + name.replace("_", "-")
                with self.subTest(command=command, flag=flag):
                    status, _, _, request = self._run(
                        result, flag, "0", command=command
                    )
                    self.assertEqual(status, 0)
                    assert request.options is not None
                    actual = request.options.values
                    self.assertEqual(
                        {key: actual[key] for key in names},
                        {**expected, name: None},
                    )

    def test_heap_migration(self) -> None:
        """Rejects both retired spellings before touching any job resources."""
        with (
            mock.patch.object(cli, "_destination") as destination,
            mock.patch.object(_cache, "prepare") as prepare,
            mock.patch("subprocess.Popen", side_effect=AssertionError),
            mock.patch.object(tracer, "Session") as session,
        ):
            for command in ("trace", "visualize", "breakpoints"):
                for flags in (
                    ["--heap-mib", "256"],
                    ["--compiler-heap-mib=512", "--heap-mib=256"],
                ):
                    notices = io.StringIO()
                    with (
                        self.subTest(command=command, flags=flags),
                        mock.patch.object(
                            sys,
                            "argv",
                            ["codevis", command, "Demo.java", *flags],
                        ),
                        contextlib.redirect_stderr(notices),
                        self.assertRaises(SystemExit) as raised,
                    ):
                        cli.main(tracer=_standalone.trace)
                    self.assertEqual(raised.exception.code, 2)
                    message = notices.getvalue()
                    self.assertIn("--heap-mib is retired", message)
                    self.assertIn("--compiler-heap-mib", message)
                    for role in ("worker", "guest"):
                        self.assertEqual(
                            f"--{role}-heap-mib" in message,
                            command != "breakpoints",
                        )
            destination.assert_not_called()
            prepare.assert_not_called()
            session.assert_not_called()

    def test_heap_flags(self) -> None:
        """Forwards distinct maxima and preserves arguments after --."""
        guest_args = [
            "--heap-mib",
            "256",
            "--guest-heap-mib=512",
            "--worker-heap-mib",
            "128",
            "--compiler-heap-mib=768",
        ]
        for command in ("trace", "visualize"):
            for guest in (256, "jvm-default"):
                argv = [
                    "codevis",
                    command,
                    "Demo.java",
                    "--no-source-discovery",
                    "--compiler-heap-mib=768",
                    "--worker-heap-mib",
                    "384",
                    "--guest-heap-mib",
                    str(guest),
                    "--",
                    *guest_args,
                ]
                with (
                    self.subTest(command=command, guest=guest),
                    mock.patch.object(sys, "argv", argv),
                    contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO())),
                    contextlib.redirect_stderr(io.StringIO()),
                    mock.patch.object(tracer, "Session") as session,
                ):
                    submit = session.return_value.__enter__.return_value.trace
                    submit.return_value = _job()
                    self.assertEqual(cli.main(tracer=_standalone.trace), 0)
                request = submit.call_args.args[0]
                self.assertEqual(request.args, tuple(guest_args))
                settings = session.call_args.args[0].resolve(request.options)
                self.assertEqual(settings["compiler_heap_mib"], 768)
                self.assertEqual(settings["guest_heap_mib"], guest)
                self.assertEqual(settings["worker_heap_mib"], 384)
                self.assertNotIn("worker_heap_mib", request.options.values)

    def test_compiler_heap(self) -> None:
        """Discovery submits only the compiler and source settings."""
        output = io.BytesIO()
        with (
            mock.patch.object(tracer, "Session") as session,
            contextlib.redirect_stderr(io.StringIO()),
            contextlib.redirect_stdout(io.TextIOWrapper(output)),
        ):
            engine = session.return_value.__enter__.return_value
            engine.breakpoints.return_value = (tracer.Location("Demo.java", 3),)
            argv = [
                "codevis",
                "breakpoints",
                "Demo.java",
                "--no-source-discovery",
                "--compiler-heap-mib=768",
            ]
            with mock.patch.object(sys, "argv", argv):
                self.assertEqual(cli.main(tracer=_standalone.trace), 0)
            self.assertEqual(output.getvalue().strip(), b"Demo.java:3")
            request = engine.breakpoints.call_args.args[0]
            self.assertEqual(request.options.values["compiler_heap_mib"], 768)
            self.assertNotIn("guest_heap_mib", request.options.values)
            for invalid in (
                "--guest-heap-mib=512",
                "--worker-heap-mib=512",
                "--compiler-heap-mib=jvm-default",
            ):
                with (
                    mock.patch.object(sys, "argv", [*argv, invalid]),
                    self.assertRaises(SystemExit) as raised,
                ):
                    cli.main(tracer=_standalone.trace)
                self.assertEqual(raised.exception.code, 2)
            engine.breakpoints.assert_called_once()
            engine.trace.assert_not_called()

    def test_invalid_limits(self) -> None:
        """Rejects malformed budgets and zero heaps before dispatch."""
        with (
            mock.patch.object(tracer, "Session") as session,
            mock.patch.object(_cache, "prepare") as prepare,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            for command in ("trace", "visualize"):
                for flag in (
                    "--timeout-ms=-1",
                    "--max-elements=bad",
                    "--guest-heap-mib=0",
                    "--worker-heap-mib=jvm-default",
                    "--compiler-heap-mib=-1",
                ):
                    with (
                        self.subTest(command=command, flag=flag),
                        mock.patch.object(
                            sys,
                            "argv",
                            [
                                "codevis",
                                command,
                                "Demo.java",
                                "--no-source-discovery",
                                flag,
                            ],
                        ),
                        self.assertRaises(SystemExit) as raised,
                    ):
                        cli.main(tracer=_standalone.trace)
                    self.assertEqual(raised.exception.code, 2)
            prepare.assert_not_called()
            session.assert_not_called()

    def test_formats(self) -> None:
        """The same Java inputs and budgets feed trace and drawing formats."""
        result = _job()
        requests = []
        for command, options in (
            ("trace", ()),
            ("trace", ("--format", "modern")),
            ("visualize", ("--format", "svg")),
            ("visualize", ("--format", "png")),
        ):
            status, payload, notices, job = self._run(
                result,
                *options,
                "--max-snapshots",
                "2",
                "--timeout-ms",
                "10000",
                command=command,
            )
            self.assertEqual(status, 0, notices)
            self.assertIn("fresh request", notices)
            self.assertIn("original", notices)
            requests.append(job)
            if not options:
                self.assertEqual(core.loads(payload).output("stdout"), "a�")
                self.assertEqual(json.loads(payload)["format"], "codevis.trace")
            elif command == "trace":
                self.assertEqual(payload, tracer.dumps(result, format="modern"))
                trace = core.loads(payload)
                self.assertEqual(trace.output("stdout", 2), "a")
                self.assertEqual(trace.output("stderr"), "tail")
            elif options[-1] == "svg":
                self.assertIn(b"<svg", payload)
            else:
                self.assertTrue(payload.startswith(b"\x89PNG"))
        first = requests[0]
        self.assertEqual(requests, [first] * 4)
        self.assertEqual(first.paths, (pathlib.Path("Demo.java"),))
        self.assertEqual(first.args, ("x",))
        self.assertEqual(first.stdin, "abc")
        settings = tracer.SessionOptions().resolve(first.options)
        self.assertEqual(settings["max_snapshots"], 2)
        self.assertEqual(settings["timeout_ms"], 10000)
        self.assertEqual(settings["max_source_files"], 256)
        self.assertTrue(settings["all_breakpoints"])
        self.assertTrue(settings["remove_main_args"])
        self.assertEqual(settings["type_style"], "simple")

    def test_partial(self) -> None:
        """A stopped job delivers its complete envelope with status one."""
        result = _job("snapshot_limit")
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "run.json")
            status, payload, notices, _ = self._run(
                result, "--format", "modern", "-o", str(path)
            )
            self.assertEqual((status, payload), (1, b""))
            self.assertIn("snapshot_limit", notices)
            self.assertEqual(
                path.read_bytes(), tracer.dumps(result, format="modern")
            )
            trace = core.load(path)
            self.assertEqual(trace.stop_reason, "limit")
            self.assertEqual(
                trace.render_decision(), core.RenderDecision.NEEDS_PERMISSION
            )
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_exception(self) -> None:
        """A guest failure still requires permission to draw retained hits."""
        original = _job()
        capture = original.capture
        assert capture is not None
        result = original._replace(
            status="failed",
            reason="guest_exception",
            guest_outcome=("uncaught_exception", "java.lang.Error"),
            guest_exit_code=1,
            capture=capture._replace(completeness="incomplete"),
        )
        status, payload, notices, _ = self._run(result, "--format", "modern")
        self.assertEqual(status, 1)
        self.assertIn("guest_exception", notices)
        trace = core.loads(payload)
        self.assertEqual(trace.guest_outcome.kind, "uncaught_exception")
        self.assertEqual(trace.guest_outcome.exit_code, 1)
        self.assertEqual(
            trace.render_decision(), core.RenderDecision.NEEDS_PERMISSION
        )

    def test_empty_recording(self) -> None:
        """A missed breakpoint leaves useful output even on write failure."""
        original = _job()
        capture = original.capture
        assert capture is not None
        counts = dict.fromkeys(
            ("snapshotsCaptured", "snapshotsRetained", "retainedBytes"), 0
        )
        result = original._replace(
            capture=capture._replace(steps=()),
            context=original.context._replace(
                counters={**original.context.counters, **counts}
            ),
        )
        status, payload, _, _ = self._run(result, "--format", "modern")
        self.assertEqual(status, 0)
        trace = core.loads(payload)
        self.assertEqual(trace.steps, ())
        self.assertEqual(trace.output("stdout"), "a�")
        self.assertEqual(trace.output("stderr"), "tail")
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(cli, "_write", side_effect=OSError("full")),
        ):
            path = pathlib.Path(folder, "run.json")
            status, payload, notices, _ = self._run(
                result, "--format", "modern", "-o", str(path)
            )
            self.assertEqual((status, payload), (3, b""))
            self.assertFalse(path.exists())
            (saved,) = path.parent.glob("*.trace.json")
            self.assertIn(str(saved), notices)
            recovered = core.load(saved)
            self.assertEqual(recovered.steps, ())
            self.assertEqual(recovered.output("stdout"), "a�")
            self.assertEqual(recovered.output("stderr"), "tail")

    def test_no_recording(self) -> None:
        """Compilation failure writes a null trace only for modern output."""
        original = _job()
        context = original.context._replace(
            counters={
                name: None if name in ("stdoutBytes", "stderrBytes") else 0
                for name in original.context.counters
            },
            code=None,
            sources=None,
            entry_file=None,
            stdin=None,
            uncaptured_output=("", ""),
        )
        result = original._replace(
            status="failed",
            phase="compile",
            reason="compile_error",
            capture=None,
            guest_outcome=None,
            guest_exit_code=None,
            context=context,
        )
        status, payload, notices, _ = self._run(result, "--format", "modern")
        self.assertEqual(status, 1)
        self.assertIn("compile_error", notices)
        self.assertNotIn("Recovered", notices)
        self.assertEqual(payload, tracer.dumps(result, format="modern"))
        self.assertIsNone(json.loads(payload)["trace"])
        self.assertEqual(self._run(result)[:2], (1, b""))

    def test_unknown_cause(self) -> None:
        """Recovers the full recording when a thread event lacks a cause."""
        self._check_refusal(
            _threaded_job(("unknown",)), "unknown cause at step 2"
        )

    def test_refusal(self) -> None:
        """A byte bound cannot become an exact offset, even with permission."""
        original = _job()
        capture = original.capture
        assert capture is not None
        bound = ("upper_bound", 3, "byte")
        steps = tuple(step._replace(input=bound) for step in capture.steps)
        result = original._replace(
            capture=capture._replace(steps=steps, final_input=bound),
            context=original.context._replace(stdin="abc"),
        )
        self._check_refusal(result, "UTF-16")

    def _check_refusal(self, result: tracer.Result, diagnostic: str) -> None:
        """Checks recovery with and without explicit loss permission.

        Args:
            result: A captured job that modern v1 cannot represent.
            diagnostic: Expected explanation on stderr.
        """
        expected = java.adapt(cast(java.Result, result)).trace
        assert result.capture
        for options in ((), ("--allow-lossy",)):
            with tempfile.TemporaryDirectory() as folder:
                path = pathlib.Path(folder, "run.json")
                path.write_bytes(b"original")
                status, payload, notices, _ = self._run(
                    result,
                    "--format",
                    "modern",
                    "-o",
                    str(path),
                    "--force",
                    *options,
                )
                self.assertEqual((status, payload), (3, b""))
                self.assertIn(diagnostic, notices)
                self.assertEqual(path.read_bytes(), b"original")
                (saved,) = path.parent.glob("*.trace.json")
                self.assertIn(str(saved), notices)
                trace = core.load(saved)
                self.assertEqual(trace, expected)
                cursor = trace.snapshot(1).input
                self.assertEqual(
                    (cursor.kind, cursor.position, cursor.unit),
                    result.capture.steps[0].input,
                )
                self.assertEqual(trace.output("stdout"), "a�")


class StandaloneReuse(unittest.TestCase):
    """Checks real cache decisions with a synthetic JDK and observed sources."""

    def setUp(self) -> None:
        """Creates a private toolchain and forbids any child process."""
        self.root = pathlib.Path(
            self.enterContext(tempfile.TemporaryDirectory())
        )
        self.enterContext(
            mock.patch("subprocess.Popen", side_effect=AssertionError)
        )
        self.enterContext(
            mock.patch.dict(
                os.environ, {"JAVA_HOME": str(self.root)}, clear=True
            )
        )
        for name in (
            "release",
            "bin/java",
            "bin/javac",
            "bin/java.exe",
            "bin/javac.exe",
            "lib/modules",
            "lib/server/libjvm.so",
            "lib/server/libjvm.dylib",
            "bin/server/jvm.dll",
            "producer.py",
            "adapter.py",
        ):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"original")
        self.producer = self.root / "producer.py"
        self.adapter = self.root / "adapter.py"
        self.enterContext(
            mock.patch.object(
                _standalone, "_producer", return_value=[self.producer]
            )
        )
        self.enterContext(
            mock.patch.object(_standalone, "__file__", str(self.adapter))
        )
        session = self.enterContext(mock.patch.object(tracer, "Session"))
        self.standalone = session
        self.submit = session.return_value.__enter__.return_value.trace
        self.submit.return_value = _job()
        self.source = self.root / "Demo.java"
        code = self.submit.return_value.context.code
        assert code is not None
        self.source.write_bytes(code.encode())
        self.job = codevis.Job.from_file(self.source)

    def _trace(self, job: codevis.Job) -> codevis.TraceResult:
        """Requests reuse through a new integrated session.

        Args:
            job: Explicit or discovery-based submission.

        Returns:
            Result with its cache decision and diagnostics.
        """
        return codevis.trace(
            job, tracer=_standalone.trace, cache="reuse", cache_dir=self.root
        )

    def test_identity(self) -> None:
        """Builds, runtime bytes and environment invalidate earlier hits."""
        first = self._trace(self.job)
        self.assertIsNotNone(first.cache_identity)
        self.assertFalse(first.cached)
        self.assertTrue(self._trace(self.job).cached)
        self.submit.assert_called_once()
        for artifact in (
            self.producer,
            self.adapter,
            self.root / "lib/modules",
        ):
            with self.subTest(artifact=artifact.name):
                artifact.write_bytes(b"modified")
                self.assertFalse(self._trace(self.job).cached)
                self.assertTrue(self._trace(self.job).cached)
        os.environ["EXAMPLE"] = "changed"
        self.assertFalse(self._trace(self.job).cached)
        self.assertTrue(self._trace(self.job).cached)
        self.assertEqual(self.submit.call_count, 5)

    def test_heap_options(self) -> None:
        """Explains retired and misplaced options before any submission."""
        for overrides in (
            {"heap_mib": 256},
            {"guest_heap_mib": 256, "heap_mib": 256},
        ):
            with self.assertRaisesRegex(
                TypeError,
                "heap_mib is retired.*guest_heap_mib.*compiler_heap_mib"
                ".*TraceOptions.*worker_heap_mib.*Session only",
            ):
                codevis.TraceOptions(**cast(_jobs._Overrides, overrides))
        with self.assertRaisesRegex(TypeError, "worker_heap_mib on Session"):
            codevis.TraceOptions(
                **cast(_jobs._Overrides, {"worker_heap_mib": 512})
            )
        for invalid in (None, True, 0, -1, 2**31, 1.5, "512", "jvm-default"):
            for name in (
                "guest_heap_mib",
                "compiler_heap_mib",
                "worker_heap_mib",
            ):
                if name == "guest_heap_mib" and invalid == "jvm-default":
                    continue
                overrides = cast(_jobs._Overrides, {name: invalid})
                with self.assertRaisesRegex(ValueError, name):
                    codevis.Session(tracer=_standalone.trace, **overrides)
                if name != "worker_heap_mib":
                    with self.assertRaisesRegex(ValueError, name):
                        codevis.TraceOptions(**overrides)
        self.standalone.assert_not_called()

    def test_heap_inheritance(self) -> None:
        """Restores independent job limits and shares only equal cache keys."""
        automatic = dataclasses.replace(
            self.job, options=codevis.TraceOptions(guest_heap_mib="jvm-default")
        )
        restored = dataclasses.replace(
            self.job, options=codevis.TraceOptions(compiler_heap_mib=512)
        )
        explicit = dataclasses.replace(
            self.job,
            options=codevis.TraceOptions(
                compiler_heap_mib=768, guest_heap_mib=256
            ),
        )
        with codevis.Session(
            tracer=_standalone.trace,
            cache="reuse",
            cache_dir=self.root,
            worker_heap_mib=384,
            compiler_heap_mib=768,
            guest_heap_mib=256,
        ) as session:
            for job, compiler, guest in (
                (self.job, 768, 256),
                (automatic, 768, "jvm-default"),
                (restored, 512, 256),
            ):
                self.assertFalse(session.trace(job).cached)
                request = self.submit.call_args.args[0]
                settings = self.standalone.call_args.args[0].resolve(
                    request.options
                )
                self.assertEqual(settings["guest_heap_mib"], guest)
                self.assertEqual(settings["compiler_heap_mib"], compiler)
                self.assertEqual(settings["worker_heap_mib"], 384)
            self.assertTrue(session.trace(explicit).cached)
            self.assertTrue(session.trace(self.job).cached)
            with self.assertRaisesRegex(ValueError, "guest_heap_mib"):
                session.breakpoints(automatic)
        self.assertFalse(self._trace(explicit).cached)
        self.assertTrue(self._trace(explicit).cached)
        self.assertEqual(self.submit.call_count, 4)
        with (
            codevis.Session(cache="reuse", cache_dir=self.root) as preview,
            mock.patch.object(_cache, "prepare") as prepare,
        ):
            with self.assertRaisesRegex(ValueError, "heaps must match"):
                preview.trace_all((self.job, explicit))
            prepare.assert_not_called()

    def test_shared_engine(self) -> None:
        """Hits skip engine startup and fresh calls share the pinned JDK."""

        def open_session() -> codevis.Session:
            """Opens an independent session with identical reuse settings.

            Returns:
                A session sharing the test cache and one JVM slot.
            """
            return codevis.Session(
                tracer=_standalone.trace,
                jvm_limit=1,
                cache="reuse",
                cache_dir=self.root,
            )

        with open_session() as session:
            self.assertFalse(session.trace(self.job).cached)
        self.standalone.reset_mock()
        with open_session() as session:
            self.assertTrue(session.trace(self.job).cached)
        self.standalone.assert_not_called()
        other = dataclasses.replace(self.job, args=("other",))
        with open_session() as session:
            results = session.trace_all((other, self.job, other))
            self.assertEqual([r.cached for r in results], [False, True, False])
            with mock.patch.dict(
                os.environ, {"JAVA_HOME": str(self.root / "other")}
            ):
                session.breakpoints(self.job)
                session.trace(self.job)
            self.standalone.assert_called_once()
            effective = self.standalone.call_args.args[0].resolve(None)
            self.assertEqual(effective["jdk_home"], self.root.resolve())
            self.assertEqual(effective["max_jvms"], 1)
            self.assertEqual(self.submit.call_count, 3)
            self.standalone.return_value.__exit__.assert_not_called()
        self.standalone.return_value.__exit__.assert_called_once()

    def test_session_budgets(self) -> None:
        """Resolves independent inherited, disabled and restored job limits."""
        jobs = (
            self.job,
            dataclasses.replace(
                self.job, options=codevis.TraceOptions(timeout_ms=None)
            ),
            dataclasses.replace(
                self.job, options=codevis.TraceOptions(timeout_ms=30_000)
            ),
            dataclasses.replace(
                self.job, options=codevis.TraceOptions(max_snapshots=10)
            ),
        )
        for timeout_ms, batch in ((7000, jobs), (None, jobs[::-1])):
            with (
                codevis.Session(
                    tracer=_standalone.trace,
                    timeout_ms=timeout_ms,
                    max_snapshots=4,
                ) as session,
                mock.patch.object(
                    _standalone, "_execute", wraps=_standalone._execute
                ) as execute,
            ):
                results = session.trace_all(batch)
            self.assertTrue(all(result.trace for result in results))
            observed = []
            for call in execute.call_args_list:
                settings = call.args[0].options.values
                observed.append(
                    (settings["timeout_ms"], settings["max_snapshots"])
                )
            self.assertCountEqual(
                observed,
                [
                    (timeout_ms, 4),
                    (None, 4),
                    (30_000, 4),
                    (timeout_ms, 10),
                ],
            )
        self.assertEqual(self.job.options.timeout_ms, 30_000)
        self.assertEqual(self.job.options.max_snapshots, 1000)

    def test_untimed_cancellation(self) -> None:
        """Each standalone submission observes only its owning session."""
        with (
            codevis.Session(tracer=_standalone.trace, timeout_ms=None) as first,
            codevis.Session(tracer=_standalone.trace, timeout_ms=None) as other,
        ):
            first.trace(self.job)
            first_stop = self.standalone.call_args.kwargs["_cancel"]
            other.trace(self.job)
            other_stop = self.standalone.call_args.kwargs["_cancel"]
            self.assertFalse(first_stop.is_set())
            first.close()
            self.assertTrue(first_stop.is_set())
            self.assertFalse(other_stop.is_set())
        self.assertTrue(other_stop.is_set())

    def test_budget_keys(self) -> None:
        """Cache keys use effective limits even for unbounded reads."""
        for name in _job().context.limits:
            with self.subTest(name=name):
                job = dataclasses.replace(self.job, args=(name,))
                disabled = dataclasses.replace(
                    job,
                    options=codevis.TraceOptions(
                        **cast(_jobs._Budgets, {name: None})
                    ),
                )
                finite = dataclasses.replace(
                    job,
                    options=codevis.TraceOptions(
                        **cast(_jobs._Budgets, {name: 777})
                    ),
                )
                with codevis.Session(
                    tracer=_standalone.trace,
                    cache="reuse",
                    cache_dir=self.root,
                    **cast(_jobs._Budgets, {name: None}),
                ) as session:
                    self.assertFalse(session.trace(job).cached)
                    self.assertFalse(session.trace(finite).cached)
                self.assertTrue(self._trace(disabled).cached)
                self.assertFalse(self._trace(job).cached)
                with codevis.Session(
                    tracer=_standalone.trace,
                    cache="reuse",
                    cache_dir=self.root,
                    **cast(_jobs._Budgets, {name: 777}),
                ) as session:
                    self.assertTrue(session.trace(job).cached)
        self.assertEqual(self.submit.call_count, 33)

    def test_preview_preflight(self) -> None:
        """An unsupported last job prevents preview lookup and execution."""
        with (
            codevis.Session(cache="reuse", cache_dir=self.root) as session,
            mock.patch.object(_cache, "prepare") as prepare,
        ):
            for name in _job().context.limits:
                job = dataclasses.replace(
                    self.job,
                    options=codevis.TraceOptions(
                        **cast(_jobs._Budgets, {name: None})
                    ),
                )
                with self.assertRaisesRegex(ValueError, name):
                    session.trace_all((self.job, job))
                with self.assertRaisesRegex(ValueError, name):
                    session.breakpoints(job)
                for invalid in (0, -1, True, 1.5, "1", 2**31):
                    for factory in (codevis.TraceOptions, codevis.Session):
                        with self.assertRaisesRegex(ValueError, name):
                            factory(**cast(_jobs._Budgets, {name: invalid}))
            prepare.assert_not_called()
            self.submit.assert_not_called()

    def test_bypassed_sources(self) -> None:
        """Unverified source discovery does not invalidate a verified build."""
        discovery = dataclasses.replace(
            self.job, options=codevis.TraceOptions(source_roots=(self.root,))
        )
        with codevis.Session(
            tracer=_standalone.trace, cache="reuse", cache_dir=self.root
        ) as session:
            self.assertFalse(session.trace(discovery).cached)
            self.assertFalse(session.trace(self.job).cached)
            self.assertTrue(session.trace(self.job).cached)
        self.standalone.assert_called_once()
        self.assertEqual(self.submit.call_count, 2)

    def test_worker_build(self) -> None:
        """A surviving worker cannot prove it loaded a replacement build."""
        with codevis.Session(
            tracer=_standalone.trace,
            cache="reuse",
            cache_dir=self.root,
            jvm_limit=2,
        ) as session:
            original = session.trace(self.job)
            self.assertIsNotNone(original.cache_identity)
            self.producer.write_bytes(b"replacement")
            changed = session.trace(self.job)
            self.assertFalse(changed.cached)
            self.assertIsNotNone(changed.trace)
            self.assertIsNone(changed.cache_identity)
            self.assertIn("Cache write skipped", str(changed.diagnostics))
            self.assertFalse(session.trace(self.job).cached)
        self.assertEqual(self.submit.call_count, 3)
        self.assertFalse(self._trace(self.job).cached)
        self.assertTrue(self._trace(self.job).cached)

    def test_changed_build(self) -> None:
        """Replacing a build during execution prevents publication."""
        replacement = self.root / "replacement"
        replacement.write_bytes(self.producer.read_bytes())

        def replace_build(request: tracer.Job) -> tracer.Result:
            """Swaps the producer file after the initial verification.

            Args:
                request: Standalone job prepared for execution.

            Returns:
                A successful recording with matching source text.
            """
            self.assertEqual(request.paths, self.job.files)
            replacement.replace(self.producer)
            return _job()

        self.submit.side_effect = replace_build
        result = self._trace(self.job)
        self.assertIsNotNone(result.trace)
        self.assertIsNone(result.cache_identity)
        self.assertIn("Cache write skipped", str(result.diagnostics))
        self.assertFalse(codevis.inspect_cache(self.root))

    def test_consumed_sources(self) -> None:
        """Restoring a dependency cannot disguise a different submission."""
        dependency = self.root / "Helper.java"
        original = "class Helper {}\r\n"
        dependency.write_bytes(original.encode())
        job = codevis.Job.from_files((self.source, dependency))
        result = _job()
        assert result.context.sources is not None
        sources = {**result.context.sources, "Helper.java": original}
        changed = {**sources, "Helper.java": original.replace("\r\n", "\n")}
        self.submit.return_value = result._replace(
            context=result.context._replace(sources=changed)
        )
        mismatch = self._trace(job)
        self.assertIsNotNone(mismatch.trace)
        self.assertIsNone(mismatch.cache_identity)
        self.assertIn("Cache write skipped", str(mismatch.diagnostics))
        self.assertFalse(codevis.inspect_cache(self.root))

        self.submit.return_value = result._replace(
            context=result.context._replace(sources=sources)
        )
        self.assertFalse(self._trace(job).cached)
        self.assertTrue(self._trace(job).cached)
        dependency.write_bytes(changed["Helper.java"].encode())
        self.assertFalse(self._trace(job).cached)
        self.assertEqual(self.submit.call_count, 3)

    def test_single_submission(self) -> None:
        """Single-file markers use the original text, including separators."""
        result = _job()
        assert result.context.code is not None
        bundle = "// --- Demo.java ---\n" + result.context.code
        self.submit.return_value = result._replace(
            context=result.context._replace(code=bundle)
        )
        job = codevis.Job.from_text(bundle)
        self.assertFalse(self._trace(job).cached)
        self.assertTrue(self._trace(job).cached)
        self.source.write_bytes(bundle.encode())
        self.assertFalse(self._trace(self.job).cached)
        self.assertTrue(self._trace(self.job).cached)
        self.assertEqual(self.submit.call_count, 2)

    def test_bypass(self) -> None:
        """Discovery and unverified tools execute without trusting a hit."""
        self.assertIsNotNone(self._trace(self.job).cache_identity)
        discovery = dataclasses.replace(
            self.job, options=codevis.TraceOptions(source_roots=(self.root,))
        )
        self.assertIn("Cache bypassed", str(self._trace(discovery).diagnostics))
        with mock.patch.dict(os.environ, {"JDK_JAVAC_OPTIONS": "@extra"}):
            self.assertIn(
                "Cache bypassed", str(self._trace(self.job).diagnostics)
            )
        self.producer.unlink()
        self.assertIn("Cache bypassed", str(self._trace(self.job).diagnostics))
        with mock.patch.object(
            _standalone, "prepare", side_effect=AssertionError
        ):
            fresh = codevis.trace(self.job, tracer=_standalone.trace)
        self.assertIsNone(fresh.cache_identity)
        self.assertEqual(self.submit.call_count, 5)


class CachedExport(unittest.TestCase):
    """Reopens verified Java jobs in fresh root sessions without Java."""

    def setUp(self) -> None:
        """Isolates storage and supplies an independently identified job."""
        self.root = pathlib.Path(
            self.enterContext(tempfile.TemporaryDirectory())
        )
        self.enterContext(
            mock.patch("subprocess.Popen", side_effect=AssertionError)
        )
        session = self.enterContext(mock.patch.object(tracer, "Session"))
        self.submit = session.return_value.__enter__.return_value.trace
        self.submit.return_value = _job()
        identity = codevis.CacheIdentity("java", "adapter", "fixture")
        self.engine = mock.Mock(spec=["cache_identity"])
        self.engine.cache_identity.return_value = identity

        def execute(job: codevis.Job) -> codevis.TraceResult:
            """Attests the fixed test inputs after standalone adaptation.

            Args:
                job: Integrated request built by the CLI.

            Returns:
                Native recording with a matching test identity.
            """
            return dataclasses.replace(
                _standalone.trace(job), cache_identity=identity
            )

        self.engine.side_effect = execute

    def _run(
        self, *options: str, command: str = "trace", argument: str = "x"
    ) -> tuple[int, bytes, str]:
        """Issues one CLI request with reuse enabled.

        Args:
            *options: Delivery flags.
            command: Root CLI operation.
            argument: Guest argument included in the key.

        Returns:
            Status, stdout bytes and separate notices.
        """
        argv = [
            "codevis",
            command,
            "Demo.java",
            "--no-source-discovery",
            "--cache",
            "reuse",
            "--cache-dir",
            str(self.root),
            *options,
            "--",
            argument,
        ]
        output = io.BytesIO()
        notices = io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.TextIOWrapper(output)),
            contextlib.redirect_stderr(notices),
        ):
            status = cli.main(tracer=self.engine)
            return status, output.getvalue(), notices.getvalue()

    def test_reuse(self) -> None:
        """Native and image requests preserve facts for later delivery."""
        for command, argument in (("trace", "x"), ("visualize", "y")):
            original = _job()
            original.context.counters.update(
                stdoutBytes=2 if argument == "x" else 4,
                elapsedMillis=42 if argument == "x" else 51,
            )
            result = original._replace(
                context=original.context._replace(args=(argument,)),
                label_quality="unsupported",
                diagnostics=("deterministic fallback",),
            )
            self.submit.return_value = result
            status, _, notices = self._run(command=command, argument=argument)
            self.assertEqual(status, 0, notices)
            self.assertIn("fresh request", notices)
        self.assertEqual(self.submit.call_count, 2)
        self.submit.side_effect = AssertionError("unexpected fresh execution")
        for argument, count_bytes, elapsed_ms in (("x", 2, 42), ("y", 4, 51)):
            status, payload, notices = self._run(
                "--format", "modern", argument=argument
            )
            self.assertEqual(status, 0, notices)
            self.assertIn("cache hit", notices)
            self.assertIn("deterministic fallback", notices)
            doc = json.loads(payload)
            self.assertEqual(doc["diagnostics"], ["deterministic fallback"])
            self.assertEqual(doc["args"], [argument])
            self.assertEqual(doc["counters"]["stdoutBytes"], count_bytes)
            self.assertEqual(doc["counters"]["elapsedMillis"], elapsed_ms)
            self.assertEqual(doc["limits"]["snapshots"], 2)
            self.assertEqual(doc["stdout"], "a�")
            self.assertEqual(doc["stderr"], "tail")
            trace = core.loads(payload)
            self.assertEqual(trace.output("stdout", 2), "a")
            self.assertEqual(trace.snapshot(1).cause, ("line_step",))
        self.assertEqual(self.engine.call_count, 2)

    def test_missing_facts(self) -> None:
        """A valid hit stays usable after modern delivery is refused."""
        self._check_missing_facts(("elapsedMillis", "phase", "java"))

    def test_unknown_cause(self) -> None:
        """Missing job facts cannot hide the affected multithread step."""
        self.submit.return_value = _threaded_job(("unknown",))
        self._check_missing_facts(("phase", "java"), unknown_step=2)

    def test_known_cause(self) -> None:
        """A known entry return leaves only the missing facts to report."""
        self.submit.return_value = _threaded_job(("method_exit", "7", True))
        self._check_missing_facts(("phase", "java"))

    def _check_missing_facts(
        self,
        missing_fields: tuple[str, ...],
        *,
        unknown_step: int | None = None,
    ) -> None:
        """Checks refusal, recovery and reuse after removing each field.

        Args:
            missing_fields: Job fields to remove independently.
            unknown_step: One-based position with an unknown cause, if any.
        """
        status, original, _ = self._run()
        self.assertEqual(status, 0)
        self.submit.side_effect = AssertionError("retry on a valid hit")
        (path,) = self.root.rglob("*.entry")
        original_entry = path.read_bytes().split(b"\n", 1)[1]
        target = self.root / "existing.json"
        target.write_bytes(b"keep")
        for missing in missing_fields:
            entry = json.loads(original_entry)
            self.assertIsNone(entry.get("modern"))
            entry["modern"] = '{"format":"modern","steps":[]}'
            if missing == "java":
                del entry["java"]
            elif missing == "phase":
                del entry["java"]["phase"]
            else:
                del entry["java"]["context"]["counters"][missing]
            encoded = json.dumps(entry).encode()
            stored = _cache._checksum(path, encoded) + b"\n" + encoded
            path.write_bytes(stored)
            for options in ((), ("--allow-lossy",)):
                status, payload, notices = self._run(
                    "--format", "modern", "--force", "-o", str(target), *options
                )
                self.assertEqual((status, payload), (3, b""))
                self.assertIn("cache hit", notices)
                self.assertIn(
                    "job facts" if missing == "java" else missing, notices
                )
                if unknown_step is not None:
                    self.assertIn(
                        f"unknown cause at step {unknown_step}", notices
                    )
                else:
                    self.assertNotIn("unknown cause", notices)
                self.assertEqual(target.read_bytes(), b"keep")
                (saved,) = self.root.glob("*.trace.json")
                self.assertIn(str(saved), notices)
                self.assertEqual(core.load(saved), core.loads(original))
                saved.unlink()
                self.assertEqual(path.read_bytes(), stored)
            self.assertEqual(self._run()[:2], (0, original))
        self.submit.assert_called_once()

    def test_corruption(self) -> None:
        """A checksum failure permits fresh execution and reports a miss."""
        self._run()
        (path,) = self.root.rglob("*.entry")
        path.write_bytes(path.read_bytes() + b" ")
        status, payload, notices = self._run("--format", "modern")
        self.assertEqual(status, 0)
        self.assertIn("checksum mismatch", notices)
        self.assertIn("fresh request", notices)
        self.assertEqual(json.loads(payload)["diagnostics"], ["original"])
        self.assertEqual(self.submit.call_count, 2)

    def test_transient(self) -> None:
        """A verified input alone cannot authorize transient fallback."""
        for quality in ("crash", "unavailable", "timeout"):
            self.submit.return_value = _job()._replace(
                label_quality=quality, diagnostics=(quality,)
            )
            for _ in range(2):
                status, _, notices = self._run()
                self.assertEqual(status, 0)
                self.assertIn("Cache write skipped", notices)
                self.assertIn(quality, notices)
        self.assertEqual(self.submit.call_count, 6)
        self.assertFalse(codevis.inspect_cache(self.root))

    def test_label_evidence(self) -> None:
        """A missing export field cannot mask a cached worker failure."""
        self._run()
        (path,) = self.root.rglob("*.entry")
        entry = json.loads(path.read_bytes().split(b"\n", 1)[1])
        entry["java"]["label_quality"] = "crash"
        del entry["java"]["phase"]
        encoded = json.dumps(entry).encode()
        path.write_bytes(_cache._checksum(path, encoded) + b"\n" + encoded)
        status, _, notices = self._run()
        self.assertEqual(status, 0)
        self.assertIn("label quality", notices)
        self.assertIn("fresh request", notices)
        self.assertEqual(self.submit.call_count, 2)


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
        with tempfile.TemporaryDirectory() as folder:
            for cause in (("method_exit", "7", True), ("unknown",)):
                path = pathlib.Path(folder, cause[0])
                threaded = _threaded_job(cause)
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
