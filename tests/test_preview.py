"""Exercise Python and CLI paths with synthetic Java envelopes."""

import contextlib
import io
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

import codevis_core as core
from codevis_core import native

import codevis
from codevis import cli

_MAIN = "public class Main { public static void main(String[] a) {} }"


class PreviewTest(unittest.TestCase):
    """Checks one execution per job without requiring Java on a CI runner."""

    def setUp(self) -> None:
        """Creates a source, stub engine and one committed observation."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(folder))
        # Windows can report an 8.3 alias for the temporary directory.
        self.root = pathlib.Path(folder).resolve(strict=True)
        self.source_path = self.root / "Main.java"
        self.source_path.write_text(_MAIN, encoding="utf-8")
        jar = self.root / "preview.jar"
        jar.write_bytes(b"synthetic")
        self.enterContext(
            mock.patch.dict(os.environ, CODEVIS_PREVIEW_JAR=str(jar))
        )
        self.enterContext(mock.patch("shutil.which", return_value="java"))
        self.enterContext(mock.patch("os.process_cpu_count", return_value=4))
        self.launch = self.enterContext(mock.patch("codevis._preview._run"))
        self.launch.side_effect = self._engine
        self.returncode = 0
        self.response: dict[str, Any] = {
            "schemaVersion": 1,
            "format": "modern",
            "status": "completed",
            "complete": True,
            "stopReason": None,
            "diagnostics": ["compiler note"],
            "trace": {
                "format": "modern",
                "steps": [{"callStack": [], "stdout": "A"}],
            },
            "stdout": "A",
            "stderr": "",
            "counters": {},
            "limits": {
                "timeoutMillis": 30000,
                "snapshots": 1000,
                "outputBytes": 1048576,
                "heapObjects": 10000,
                "elements": 100000,
                "traceBytes": 67108864,
                "sourceBytes": 4194304,
                "sourceFiles": 256,
                "snapshotBytes": 8388608,
                "frames": 512,
                "threads": 64,
            },
        }

    def _engine(
        self, command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess:
        """Records guest input while the temporary file still exists.

        Args:
            command: Actual process arguments.
            **kwargs: Process settings, including the source bundle.

        Returns:
            The synthetic engine response for this case.
        """
        name = next(
            s.split("=", 1)[1] for s in command if s.startswith("--stdin-file=")
        )
        self.stdin_file = pathlib.Path(name)
        self.guest_input = self.stdin_file.read_bytes()
        return subprocess.CompletedProcess(
            command, self.returncode, json.dumps(self.response).encode(), b""
        )

    def _cli(
        self, *args: str, command: str = "trace", input_bytes: bytes = b"42\n"
    ) -> tuple[int, bytes, str]:
        """Runs the console entry point with isolated streams.

        Args:
            *args: Arguments following the command.
            command: Root CLI operation.
            input_bytes: Standard input for a guest or a piped trace.

        Returns:
            Status, exact stdout bytes and diagnostics.
        """
        buf = io.BytesIO()
        output = io.TextIOWrapper(buf)
        error = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["codevis", command, *args]),
            mock.patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(input_bytes))
            ),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(error),
        ):
            try:
                status = cli.main()
            except SystemExit as exc:
                status = int(str(exc.code))
            output.flush()
            return status, buf.getvalue(), error.getvalue()

    def test_saved_trace_error(self) -> None:
        """Rejects a damaged saved trace without falling back to execution."""
        saved = self.root / "broken.json"
        saved.write_bytes(b'{"format":"codevis.trace",')
        status, output, error = self._cli(str(saved), command="render")
        self.assertEqual(status, 2)
        self.assertEqual(output, b"")
        self.assertTrue(error)
        self.launch.assert_not_called()

    def test_invalid_batch_text(self) -> None:
        """Rejects unencodable input in later jobs before starting Java."""
        first = codevis.Job.from_text(_MAIN)
        for bad in (
            codevis.Job.from_text(_MAIN, stdin="\ud800"),
            codevis.Job.from_text(_MAIN, args=["\ud800"]),
        ):
            with codevis.Session() as session:
                with self.assertRaises(UnicodeEncodeError):
                    session.trace_all([first, bad])
                self.launch.assert_not_called()

    def test_batch_preflight(self) -> None:
        """Rejects a missing final source before cache access or any JVM."""
        jobs = [
            codevis.Job.from_file(p) for p in (self.source_path, "Missing.java")
        ]
        cache = self.root / "batch"
        for mode in ("off", "reuse", "refresh"):
            with (
                self.subTest(mode=mode),
                codevis.Session(cache=mode, cache_dir=cache) as session,
                mock.patch("codevis._cache._read") as lookup,
            ):
                with self.assertRaises(FileNotFoundError):
                    session.trace_all(jobs)
                lookup.assert_not_called()
                self.launch.assert_not_called()
                self.assertFalse(cache.exists())

    def test_preview_reuse(self) -> None:
        """Reuses the submitted bundle across CLI formats and Python calls."""
        home = self.root / "jdk"
        (home / "bin").mkdir(parents=True)
        (home / "lib").mkdir()
        for name in ("release", "bin/java", "bin/javac", "lib/modules"):
            (home / name).write_text(name, encoding="utf-8")
        self.enterContext(
            mock.patch("shutil.which", return_value=str(home / "bin/java"))
        )
        self.response["diagnostics"] = []
        cache = self.root / "private data"
        args = ("Main.java", "--cache", "reuse", "--cache-dir", str(cache))
        status, _, _ = self._cli("Main.java", "--cache", "reuse")
        self.assertEqual(status, 2)
        self.launch.assert_not_called()
        closed = (*args, "--no-source-discovery")
        status, stdout_bytes, err = self._cli(*closed)
        self.assertEqual(status, 0)
        self.assertIn("fresh request", err)
        self.assertEqual(native.loads(stdout_bytes).output("stdout"), "A")
        status, stdout_bytes, err = self._cli(*closed, "--format", "modern")
        self.assertEqual(status, 0)
        self.assertIn("cache hit", err)
        self.assertEqual(json.loads(stdout_bytes), self.response["trace"])
        visual = codevis.visualize_file(
            "Main.java", cache="reuse", cache_dir=cache
        )
        assert visual.trace_result
        self.assertTrue(visual.trace_result.cached)
        self.assertIsNotNone(visual.image)
        with codevis.Session(
            cache="reuse", cache_dir=cache, jvm_limit=1
        ) as session:
            job = codevis.Job.from_file("Main.java")
            hit, miss = session.trace_all([job, codevis.Job.from_text("new")])
            self.assertTrue(hit.cached)
            self.assertEqual(miss.failure, "jvm_limit")
            self.assertEqual(session.breakpoints(job).failure, "jvm_limit")
        self.launch.assert_called_once()
        for path in (
            self.source_path,
            home / "lib/modules",
            self.root / "preview.jar",
        ):
            path.write_bytes(path.read_bytes() + b" ")
            with self.subTest(changed=path):
                for expected in (False, True):
                    result = codevis.trace_file(
                        "Main.java", cache="reuse", cache_dir=cache
                    )
                    self.assertEqual(
                        result.cached, expected, result.diagnostics
                    )
        for _ in range(2):
            status, _, err = self._cli(*args)
            self.assertEqual(status, 0)
            self.assertIn("source discovery", err)
        self.assertEqual(self.launch.call_count, 6)
        self.response["classPathError"] = "worker unavailable"
        for _ in range(2):
            status, _, err = self._cli(*closed, "--", "new request")
            self.assertEqual(status, 0)
            self.assertIn("worker unavailable", err)
            self.assertIn("Cache write skipped", err)
        self.assertEqual(self.launch.call_count, 8)

    def test_text_file_and_job(self) -> None:
        """Never reads a filename as source and freezes caller-owned lists."""
        codevis.trace("Main.java")
        self.assertEqual(
            self.launch.call_args.kwargs["source_bytes"], b"Main.java"
        )
        codevis.trace_file("Main.java")
        self.assertIn(
            _MAIN.encode(), self.launch.call_args.kwargs["source_bytes"]
        )
        self.assertFalse(
            any(
                s.startswith("--source-path")
                for s in self.launch.call_args.args[0]
            )
        )
        args = ["guest"]
        files = [self.source_path]
        job = codevis.Job.from_files(files, args=args)
        args.clear()
        files.clear()
        tracer = mock.Mock(
            return_value=codevis.TraceResult(None, (), "compile_error")
        )
        self.assertEqual(
            codevis.trace(job, tracer=tracer).failure, "compile_error"
        )
        tracer.assert_called_once_with(job)
        self.assertEqual(job.files, (self.source_path,))
        self.assertEqual(job.args, ("guest",))
        with self.assertRaises(TypeError):
            codevis.trace(job, stdin="")
        with self.assertRaises(ValueError):
            codevis.Job.from_files([])
        with self.assertRaises(FileNotFoundError):
            codevis.trace_file("missing.java")
        self.assertEqual(self.launch.call_count, 2)

    def test_equivalent_requests(self) -> None:
        """Compares native bytes, budgets, source roots and guest inputs."""
        self.response["limits"]["snapshots"] = 12
        options = codevis.TraceOptions(
            source_roots=[self.root], max_snapshots=12
        )
        args = ["--max-jobs-per-worker"]
        py = codevis.trace_file(
            self.source_path, stdin="42\n", args=args, options=options
        )
        self.assertFalse(py.cached)
        self.assertIsNotNone(py.trace)
        assert py.trace
        command = self.launch.call_args.args[0]
        self.assertFalse(self.stdin_file.exists())
        self.assertIn("--max-snapshots=12", command)
        self.assertIn(f"--source-path={self.root}", command)
        self.assertEqual(command[-2:], ["--", *args])
        self.assertEqual(self.guest_input, b"42\n")
        status, stdout_bytes, err = self._cli(
            "Main.java", "--stdin", "-", "--max-snapshots", "12", "--", *args
        )
        self.assertEqual(status, 0)
        self.assertIn(py.diagnostics[0], err)
        self.assertNotIn(b"compiler note", stdout_bytes)
        self.assertEqual(stdout_bytes, native.dumps(py.trace))
        self.assertEqual(self.guest_input, b"42\n")
        self.assertEqual(self.launch.call_args.args[0][:-3], command[:-3])
        self.assertEqual(self.launch.call_count, 2)

    def test_selection(self) -> None:
        """Honors package roots, explicit overrides and multi-file selection."""
        folder = self.root / "p"
        folder.mkdir()
        entry = folder / "Main.java"
        entry.write_text(
            "/* package other; */ package p; " + _MAIN, encoding="utf-8"
        )
        helper = folder / "Helper.java"
        helper.write_text("package p; class Helper {}", encoding="utf-8")
        argv = [str(helper), str(entry), "--main-class", "p.Main"]
        self.assertEqual(self._cli(*argv)[0], 0)
        self.assertIn(
            f"--source-path={self.root}", self.launch.call_args.args[0]
        )
        self.assertTrue(
            self.launch.call_args.kwargs["source_bytes"].startswith(
                b"// --- p/Main.java"
            )
        )
        self.assertEqual(self._cli(*argv, "--source-root", "p")[0], 0)
        command = self.launch.call_args.args[0]
        self.assertIn(f"--source-path={folder}", command)
        self.assertNotIn(f"--source-path={self.root}", command)
        self.assertEqual(
            self._cli(str(helper), str(entry), "--main-class", "p.Helper")[0], 2
        )
        self.assertEqual(self.launch.call_count, 2)

    def test_package_paths(self) -> None:
        """Uses package tokens for discovery and preserves the source bytes."""
        folder = self.root / "a" / "b"
        folder.mkdir(parents=True)
        entry = folder / "Main.java"
        for declaration, root, name in (
            (
                "/* package fake; */ package a /* note */ .\n b;",
                self.root,
                "a/b/Main.java",
            ),
            ("package a. // note\n b;", self.root, "a/b/Main.java"),
            ("package a . other;", folder, "a/other/Main.java"),
            (
                'class Note { String text = """\n\\"""\npackage a.b;\n"""; }',
                folder,
                "Main.java",
            ),
        ):
            with self.subTest(declaration=declaration):
                source_bytes = (declaration + "\r\n" + _MAIN).encode()
                entry.write_bytes(source_bytes)
                self.assertEqual(self._cli(str(entry))[0], 0)
                command = self.launch.call_args.args[0]
                self.assertIn(f"--source-path={root}", command)
                self.assertEqual(
                    self.launch.call_args.kwargs["source_bytes"],
                    f"// --- {name} ---\n".encode() + source_bytes,
                )

    def test_exit_codes(self) -> None:
        """Reports guest exits independently of the preview process status."""
        self.response["counters"]["guestExitCode"] = 0
        status, stdout_bytes, _ = self._cli("Main.java", "-o", "-")
        self.assertEqual(status, 0)
        self.assertEqual(
            core.loads(stdout_bytes).guest_outcome,
            core.GuestOutcome("success", exit_code=0),
        )
        args = ["Main.java", "-o", "-", "--format", "modern"]
        status, stdout_bytes, err = self._cli(*args)
        self.assertEqual((status, stdout_bytes), (3, b""))
        self.assertIn("guest exit code", err)
        self.assertEqual(self._cli(*args, "--allow-lossy")[0], 0)
        self.response.update(
            status="failed", complete=False, stopReason="guest_exit"
        )
        self.response["counters"]["guestExitCode"] = 7
        status, stdout_bytes, _ = self._cli("Main.java", "-o", "-")
        self.assertEqual(status, 1)
        failed = core.loads(stdout_bytes)
        self.assertEqual(failed.guest_outcome.kind, "nonzero_exit")
        self.assertEqual(failed.guest_outcome.exit_code, 7)
        self.assertIsNone(failed.stop_reason)
        self.response["counters"].clear()
        _, stdout_bytes, _ = self._cli("Main.java", "-o", "-")
        self.assertEqual(
            core.loads(stdout_bytes).guest_outcome, core.GuestOutcome()
        )

    def test_stops(self) -> None:
        """Keeps later output separate and never guesses a guest result."""
        for reason, stop in [
            ("timeout", "deadline"),
            ("snapshot_limit", "limit"),
            ("guest_exception", None),
            ("unexpected", "tracer_failure"),
        ]:
            with self.subTest(reason=reason):
                self.response.update(
                    status="failed",
                    complete=False,
                    stopReason=reason,
                    stdout="AB",
                    diagnostics=["ExampleError"],
                )
                self.response["counters"]["guestExitCode"] = 1
                status, stdout_bytes, err = self._cli("Main.java", "-o", "-")
                self.assertEqual(status, 1)
                self.assertIn(reason, err)
                trace = core.loads(stdout_bytes)
                self.assertEqual(trace.stop_reason, stop)
                self.assertEqual(
                    trace.guest_outcome.exit_code, 1 if stop is None else None
                )
                self.assertEqual(trace.output("stdout", 1), "A")
                self.assertEqual(trace.output("stdout"), "AB")
                self.assertEqual(
                    trace.guest_outcome.kind,
                    "uncaught_exception" if stop is None else "unknown",
                )
                self.assertEqual(
                    trace.render_decision(),
                    core.RenderDecision.NEEDS_PERMISSION,
                )

    def test_output(self) -> None:
        """Protects existing files, refuses loss and saves one native copy."""
        target = pathlib.Path("a file.json")
        target.write_bytes(b"original")
        argv = ["Main.java", "-o", str(target)]
        self.assertEqual(self._cli(*argv)[0], 3)
        self.assertEqual(
            self._cli("Main.java", "-o", "Main.java", "--force")[0], 3
        )
        self.assertEqual(
            self._cli("Main.java", "--max-jobs-per-worker", "2")[0], 2
        )
        self.assertEqual(self._cli("Main.java", "--timeout-ms", "0")[0], 2)
        self.launch.assert_not_called()
        self.response.update(
            status="stopped", complete=False, stopReason="timeout"
        )
        argv.extend(["--force", "--format", "modern"])
        status, stdout_bytes, err = self._cli(*argv)
        self.assertEqual((status, stdout_bytes), (3, b""))
        self.assertIn("deadline", err)
        self.assertEqual(target.read_bytes(), b"original")
        (recovery,) = self.root.glob("*.trace.json")
        self.assertEqual(core.load(recovery).stop_reason, "deadline")
        self.assertEqual(self.launch.call_count, 1)
        status, stdout_bytes, err = self._cli(*argv, "--allow-lossy")
        self.assertEqual((status, stdout_bytes), (1, b""))
        self.assertIn("deadline", err)
        self.assertEqual(
            json.loads(target.read_bytes()), self.response["trace"]
        )

    def test_failures(self) -> None:
        """Distinguishes compiler, protocol and configuration errors."""
        self.response.update(
            status="failed",
            complete=False,
            trace=None,
            stopReason="compile_error",
            diagnostics=["bad source"],
        )
        with mock.patch.object(tempfile, "tempdir", str(self.root)):
            status, stdout_bytes, err = self._cli(
                "Main.java", "-o", "result.json"
            )
        self.assertEqual((status, stdout_bytes), (1, b""))
        self.assertIn("bad source", err)
        self.assertFalse(pathlib.Path("result.json").exists())
        self.assertFalse(list(self.root.glob("*.trace.json")))
        self.assertNotIn("Recovered", err)
        self.response["limits"]["timeoutMillis"] = 0
        self.assertEqual(codevis.trace("Main.java").failure, "tracer_failure")
        with mock.patch.dict(os.environ, CODEVIS_PREVIEW_JAR=""):
            self.assertEqual(self._cli("Main.java")[0], 2)
        self.assertEqual(self.launch.call_count, 2)

    def test_conflicting_outcomes(self) -> None:
        """Rejects malformed stops and distrusts a failed engine's success."""
        self.returncode = 1
        result = codevis.trace(_MAIN)
        self.assertEqual(result.failure, "tracer_failure")
        assert result.trace
        self.assertFalse(result.trace.cache_eligible)
        self.assertEqual(result.trace.guest_outcome.kind, "unknown")
        self.response["stopReason"] = 2
        malformed = codevis.trace(_MAIN)
        self.assertIsNone(malformed.trace)
        self.assertEqual(malformed.failure, "tracer_failure")

    def test_truncated_stream(self) -> None:
        """Retains late output and excludes the JVM notice from guest text."""
        self.response.update(
            status="stopped",
            complete=False,
            stopReason="output_limit",
            stdout="AB",
            stderr="Picked up JAVA_TOOL_OPTIONS: -Xmx512m\n",
            counters={"stdoutBytes": 1048576, "stderrBytes": 38},
        )
        result = codevis.trace(_MAIN)
        assert result.trace
        self.assertTrue(result.trace.stdout.truncated)
        self.assertFalse(result.trace.stderr.truncated)
        self.assertEqual(result.trace.output("stderr"), "")
        self.assertEqual(result.trace.output("stdout", 1), "A")
        self.assertEqual(result.trace.output("stdout"), "AB")

    def test_inventory(self) -> None:
        """Lists bundled names without checking for a JDK or starting Java."""
        with (
            mock.patch("shutil.which", side_effect=AssertionError),
            mock.patch.dict(os.environ, CODEVIS_PREVIEW_JAR=""),
        ):
            self.assertEqual(codevis.tracers(), ("java",))
            self.assertEqual(codevis.renderers(), ("memory-map",))
            self.assertEqual(
                self._cli(command="list"),
                (0, b"Tracers: java\nRenderers: memory-map\n", ""),
            )
            status, stdout_bytes, err = self._cli(
                "--json", "-o", "choices.json", command="list"
            )
            self.assertEqual((status, stdout_bytes, err), (0, b"", ""))
            self.assertEqual(
                json.loads(pathlib.Path("choices.json").read_bytes()),
                {"tracers": ["java"], "renderers": ["memory-map"]},
            )
        self.launch.assert_not_called()

    def _listing(
        self, rows: object, *, status: int = 0, message: bytes = b""
    ) -> None:
        """Provides a synthetic response from the compile-only command.

        Args:
            rows: JSON-compatible response data.
            status: Exit status of the compiler command.
            message: Diagnostic bytes from the engine.
        """
        self.enterContext(mock.patch("os.process_cpu_count", return_value=2))
        self.launch.side_effect = None
        self.launch.return_value = subprocess.CompletedProcess(
            [], status, json.dumps(rows).encode(), message
        )

    def test_discovery(self) -> None:
        """Checks root parity and prevents a trace launch or guest arguments."""
        helper = self.root / "Helper.java"
        helper.write_bytes(b"class Helper {}")
        self._listing(
            [
                {
                    "file": "Main.java",
                    "lineNumber": 1,
                    "validBreakpoint": False,
                },
                {"file": "Main.java", "lineNumber": 3, "validBreakpoint": True},
                {
                    "file": "Helper.java",
                    "lineNumber": 2,
                    "validBreakpoint": True,
                },
            ],
            message=b"compiler note\n",
        )
        files = [self.source_path, helper]
        job = codevis.Job.from_files(
            files,
            stdin="secret",
            args=["--secret"],
            options=codevis.TraceOptions(source_roots=[self.root]),
        )
        result = codevis.breakpoints(job)
        self.assertEqual(
            result.locations,
            (
                codevis.Breakpoint("Main.java", 3),
                codevis.Breakpoint("Helper.java", 2),
            ),
        )
        self.assertIsNone(result.failure)
        self.assertEqual(result.diagnostics, ("compiler note",))
        first = self.launch.call_args
        self.assertEqual(
            first.args[0][3:],
            ["list-breakpoints", "--json", f"--source-path={self.root}"],
        )
        self.assertNotIn(b"secret", first.kwargs["source_bytes"])
        self.assertIn(b"// --- Helper.java ---", first.kwargs["source_bytes"])
        status, stdout_bytes, err = self._cli(
            "Main.java", "Helper.java", "--json", command="breakpoints"
        )
        self.assertEqual((status, err), (0, "compiler note\n"))
        self.assertEqual(
            json.loads(stdout_bytes),
            [
                {"file": "Main.java", "line": 3},
                {"file": "Helper.java", "line": 2},
            ],
        )
        self.assertEqual(self.launch.call_args, first)
        status, stdout_bytes, _ = self._cli(
            "Main.java", "Helper.java", command="breakpoints"
        )
        self.assertEqual(
            (status, stdout_bytes), (0, b"Main.java:3\nHelper.java:2\n")
        )
        self.assertEqual(self.launch.call_count, 3)

    def test_discovery_source(self) -> None:
        """Keeps text literal and avoids inserting a phantom listing line."""
        self._listing(
            [{"lineNumber": 1, "validBreakpoint": True, "file": None}]
        )
        self.assertEqual(
            codevis.breakpoints("Main.java").locations,
            (codevis.Breakpoint(None, 1),),
        )
        self.assertEqual(
            self.launch.call_args.kwargs["source_bytes"], b"Main.java"
        )
        result = codevis.breakpoints_file("Main.java")
        self.assertEqual(
            result.locations, (codevis.Breakpoint("Main.java", 1),)
        )
        self.assertEqual(
            self.launch.call_args.kwargs["source_bytes"], _MAIN.encode()
        )
        self.assertEqual(self.launch.call_args.args[0][-1], "--json")
        self.assertEqual(
            self._cli("Main.java", "--source-root", ".", command="breakpoints")[
                0
            ],
            0,
        )
        self.assertIn(
            f"--source-path={self.root}", self.launch.call_args.args[0]
        )
        job = codevis.Job.from_file(self.source_path)
        with self.assertRaises(TypeError):
            codevis.breakpoints(job, args=[])
        provider = mock.Mock()
        provider.breakpoints.return_value = result
        self.assertIs(codevis.breakpoints(job, tracer=provider), result)
        provider.breakpoints.assert_called_once_with(job)
        provider.assert_not_called()

    def test_discovery_failures(self) -> None:
        """Keeps bad output, missing sources and compiler errors off stdout."""
        self._listing([], status=1, message=b"invalid source")
        target = self.root / "locations.json"
        target.write_bytes(b"prior")
        status, stdout_bytes, err = self._cli(
            "Main.java",
            "--json",
            "-o",
            str(target),
            "--force",
            command="breakpoints",
        )
        self.assertEqual((status, stdout_bytes), (1, b""))
        self.assertIn("invalid source", err)
        self.assertEqual(target.read_bytes(), b"prior")
        self.assertFalse(list(self.root.glob("*.trace.json")))
        self.assertEqual(
            self._cli("Main.java", "--", "arg", command="breakpoints")[0], 2
        )
        self.assertEqual(self._cli("Missing.java", command="breakpoints")[0], 2)
        self.assertEqual(
            self._cli(
                "Main.java", "-o", "Main.java", "--force", command="breakpoints"
            )[0],
            3,
        )
        self.launch.assert_called_once()
        for rows in (
            {},
            [{"validBreakpoint": 1}],
            [{"validBreakpoint": True, "lineNumber": False}],
        ):
            self._listing(rows)
            result = codevis.breakpoints("source")
            self.assertEqual(
                (result.failure, result.locations), ("discovery_error", ())
            )

    def test_discovery_budgets(self) -> None:
        """Declines insufficient budgets and reports a timed-out compilation."""
        self._listing([])
        with mock.patch("os.process_cpu_count", return_value=1):
            self.assertEqual(codevis.breakpoints(_MAIN).failure, "jvm_limit")
        options = codevis.TraceOptions(max_source_bytes=1)
        self.assertEqual(
            codevis.breakpoints("π", options=options).failure, "source_limit"
        )
        options = codevis.TraceOptions(max_source_files=1)
        bundle = "// --- A.java ---\nclass A {}\n// --- B.java ---\nclass B {}"
        self.assertEqual(
            codevis.breakpoints(bundle, options=options).failure, "source_limit"
        )
        helper = self.root / "Helper.java"
        helper.write_text("class Helper {}", encoding="utf-8")
        job = codevis.Job.from_files(
            [self.source_path, helper], options=options
        )
        self.assertEqual(codevis.breakpoints(job).failure, "source_limit")
        self.launch.assert_not_called()
        self.launch.side_effect = subprocess.TimeoutExpired("java", 2)
        options = codevis.TraceOptions(timeout_ms=2000, compiler_heap_mib=256)
        result = codevis.breakpoints(_MAIN, options=options)
        self.assertEqual(result.failure, "timeout")
        self.assertEqual(self.launch.call_args.kwargs["timeout"], 2)
        self.assertEqual(
            self.launch.call_args.kwargs["env"]["JAVA_TOOL_OPTIONS"], "-Xmx256m"
        )
        self.launch.assert_called_once()

    def test_visualize_once(self) -> None:
        """Keeps both original results and redraws without a JDK or tracer."""
        result = codevis.visualize_file(
            self.source_path, args=["hello"], stdin="42"
        )
        self.assertEqual(self.guest_input, b"42")
        assert result.trace_result and result.trace
        assert result.render_result and result.image
        self.assertFalse(result.trace_result.cached)
        self.assertEqual(result.render_result.status, "rendered")
        self.assertIs(result.trace_result.trace, result.trace)
        self.assertIs(result.render_result.image, result.image)
        self.assertIsNone(result.reason)
        self.assertIn("<svg", result.image.svg)
        saved = self.root / "a saved trace.json"
        native_bytes = native.dumps(result.trace)
        saved.write_bytes(native_bytes)
        with (
            mock.patch.dict(os.environ, CODEVIS_PREVIEW_JAR=""),
            mock.patch("shutil.which", side_effect=AssertionError),
        ):
            self.assertEqual(codevis.render(saved).image, result.image)
            dark = codevis.render(result.trace, theme="dark", width=640)
            assert dark.image
            self.assertNotEqual(dark.image.svg, result.image.svg)
            status, svg, _ = self._cli(
                "-", command="render", input_bytes=native_bytes
            )
            self.assertEqual((status, svg), (0, result.image.svg.encode()))
            status, png, _ = self._cli(
                str(saved),
                "--theme",
                "dark",
                "--width",
                "640",
                "--format",
                "png",
                command="render",
            )
            self.assertEqual((status, png), (0, dark.image.to_png()))
            self.assertEqual(
                self._cli(
                    str(saved), "-o", str(saved), "--force", command="render"
                )[0],
                3,
            )
            self.assertEqual(self._cli("-", command="render")[0], 2)
        self.assertEqual(saved.read_bytes(), native_bytes)
        self.launch.assert_called_once()

    def test_supplied_renderer(self) -> None:
        """Preflights Java support and keeps captures on a failed attempt."""
        tracer = mock.Mock(side_effect=codevis.trace)
        renderer = mock.Mock()
        renderer.supports.return_value = False
        job = codevis.Job.from_text("Main.java")
        refused = codevis.visualize(job, tracer=tracer, renderer=renderer)
        self.assertIsNone(refused.trace_result)
        assert refused.render_result and refused.reason
        self.assertEqual(refused.render_result.status, "skipped")
        self.assertIn("java", refused.reason)
        tracer.assert_not_called()
        renderer.render.assert_not_called()
        self.launch.assert_not_called()
        renderer.supports.return_value = True
        renderer.render.side_effect = OSError("font unavailable")
        result = codevis.visualize(job, tracer=tracer, renderer=renderer)
        tracer.assert_called_once_with(job)
        self.assertEqual(
            self.launch.call_args.kwargs["source_bytes"], b"Main.java"
        )
        renderer.render.assert_called_once()
        assert result.trace and result.render_result
        self.assertIs(renderer.render.call_args.args[0], result.trace)
        self.assertEqual(result.render_result.status, "failed")
        self.assertEqual(result.reason, "font unavailable")
        self.assertIsNone(result.image)
        self.assertIsNotNone(codevis.render(result.trace).image)
        renderer.render.side_effect = RuntimeError("unexpected defect")
        with self.assertRaisesRegex(RuntimeError, "unexpected defect"):
            codevis.render(result.trace, renderer=renderer)
        renderer.close.assert_not_called()
        self.launch.assert_called_once()

    def test_visualization_preflight(self) -> None:
        """Refuses invalid settings, conflicting formats and unsafe paths."""
        target = self.root / "existing.svg"
        target.write_bytes(b"prior")
        for args, status in [
            (["--step", "0"], 2),
            (["--width", "-1"], 2),
            (["--format", "svg", "-o", "figure.png"], 2),
            (["-o", str(target)], 3),
            (["-o", "Main.java", "--force"], 3),
        ]:
            with self.subTest(args=args):
                self.assertEqual(
                    self._cli("Main.java", *args, command="visualize")[0],
                    status,
                )
        with self.assertRaises(ValueError):
            codevis.visualize(_MAIN, width=0)
        with self.assertRaises(TypeError):
            codevis.visualize(
                codevis.Job.from_file(self.source_path), args=["a"]
            )
        self.assertEqual(target.read_bytes(), b"prior")
        self.launch.assert_not_called()

    def test_visualization_cli(self) -> None:
        """Uses standard execution settings and delivers only the image."""
        target = self.root / "one.PNG"
        status, stdout_bytes, err = self._cli(
            "Main.java",
            "-o",
            str(target),
            "--stdin",
            "-",
            "--",
            "hello",
            command="visualize",
        )
        self.assertEqual((status, stdout_bytes), (0, b""))
        self.assertIn("compiler note", err)
        self.assertTrue(target.read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(self.guest_input, b"42\n")
        self.assertIn("hello", self.launch.call_args.args[0])
        self.assertFalse(list(self.root.glob("*.trace.json")))
        self.launch.assert_called_once()

    def test_visualization_failure(self) -> None:
        """Distinguishes an absent capture from a missed step after tracing."""
        out = codevis.visualize(_MAIN, step=2)
        assert out.render_result and out.trace
        self.assertEqual(out.render_result.status, "skipped")
        self.assertIn("Step", out.reason or "")
        self.response.update(
            status="failed",
            complete=False,
            trace=None,
            stopReason="compile_error",
        )
        failed = codevis.visualize_file("Main.java")
        assert failed.trace_result
        self.assertEqual(failed.trace_result.failure, "compile_error")
        self.assertIsNone(failed.render_result)
        status, stdout_bytes, _ = self._cli("Main.java", command="visualize")
        self.assertEqual((status, stdout_bytes), (1, b""))
        self.assertFalse(list(self.root.glob("*.trace.json")))

    def test_visualization_retry(self) -> None:
        """Marks every retry frame even when exception capture was complete."""
        self.response.update(
            status="failed",
            complete=True,
            stopReason="guest_exception",
            diagnostics=["ArrayIndexOutOfBoundsException"],
        )
        self.response["trace"]["steps"].insert(
            0, {"callStack": [], "stdout": ""}
        )
        folder = self.root / "student examples"
        folder.mkdir()
        target = folder / "result.svg"
        target.write_bytes(b"prior")
        status, stdout_bytes, err = self._cli(
            "Main.java", "--force", "-o", str(target), command="visualize"
        )
        self.assertEqual((status, stdout_bytes), (3, b""))
        self.assertEqual(target.read_bytes(), b"prior")
        (saved,) = folder.glob("*.trace.json")
        self.assertIn("--allow-incomplete", err)
        self.assertIn(str(saved), err)
        if os.name != "nt":
            self.assertEqual(
                shlex.split(err.split("Retry: ")[1]),
                ["codevis", "render", str(saved), "--allow-incomplete"],
            )
            self.assertEqual(saved.stat().st_mode & 0o077, 0)
        original = saved.read_bytes()
        self.assertEqual(native.load(saved).completeness, "complete")
        for step, reason in [
            ("1", b"uncaught exception"),
            ("2", b"ArrayIndexOutOfBoundsException"),
        ]:
            status, stdout_bytes, _ = self._cli(
                str(saved),
                "--allow-incomplete",
                "--step",
                step,
                command="render",
            )
            self.assertEqual(status, 0)
            self.assertIn(
                b"Incomplete run / " + reason + b"</text>", stdout_bytes
            )
        self.assertEqual(saved.read_bytes(), original)
        self.launch.assert_called_once()
        self.response["complete"] = False
        status, stdout_bytes, _ = self._cli(
            "Main.java", "--allow-incomplete", command="visualize"
        )
        self.assertEqual(status, 1)
        self.assertIn(b"Incomplete run", stdout_bytes)

    def test_visualization_delivery(self) -> None:
        """Preserves both files and falls back after an adjacent save fails."""
        folder = self.root / "figures"
        folder.mkdir()
        target = folder / "frame.svg"
        target.write_bytes(b"original")
        previous = folder / "codevis-existing.trace.json"
        previous.write_bytes(b"prior")
        create = tempfile.NamedTemporaryFile

        def temporary(**options: Any) -> Any:
            """Refuses only a recovery attempt inside the output directory.

            Args:
                **options: File creation options from the CLI.

            Returns:
                A staging file or a private temporary recovery file.

            Raises:
                PermissionError: Recovery beside the target is unavailable.
            """
            if (
                options.get("suffix") == ".trace.json"
                and options["dir"] == folder
            ):
                raise PermissionError("adjacent save denied")
            return create(**options)

        with (
            mock.patch.object(tempfile, "tempdir", str(self.root)),
            mock.patch.object(tempfile, "NamedTemporaryFile", temporary),
            mock.patch("os.replace", side_effect=OSError("late failure")),
        ):
            status, stdout_bytes, err = self._cli(
                "Main.java", "-o", str(target), "--force", command="visualize"
            )
        self.assertEqual((status, stdout_bytes), (3, b""))
        self.assertIn("Image output failed: late failure", err)
        self.assertIn("Recovery failed: adjacent save denied", err)
        self.assertEqual(set(folder.iterdir()), {target, previous})
        self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual(previous.read_bytes(), b"prior")
        (saved,) = self.root.glob("*.trace.json")
        self.assertIn(str(saved), err)
        if os.name != "nt":
            self.assertEqual(saved.stat().st_mode & 0o077, 0)
        self.assertEqual(native.load(saved).output("stdout"), "A")
        self.launch.assert_called_once()

    def test_recovery_interrupt(self) -> None:
        """Closes a partial save before removing it on a second interrupt."""
        target = self.root / "frame.svg"
        target.write_bytes(b"original")
        previous = self.root / "codevis-existing.trace.json"
        previous.write_bytes(b"prior")
        before = set(self.root.iterdir())
        recovery = self.enterContext(
            tempfile.NamedTemporaryFile(dir=self.root, delete=False)
        )
        recovery.write(b"partial")
        unlink = pathlib.Path.unlink

        def remove(path: pathlib.Path, *, missing_ok: bool = False) -> None:
            """Checks the order required on systems that lock open files.

            Args:
                path: File being removed.
                missing_ok: Whether to tolerate an absent file.
            """
            if path == pathlib.Path(recovery.name):
                self.assertTrue(recovery.closed)
            unlink(path, missing_ok=missing_ok)

        with (
            mock.patch(
                "codevis_renderer_memory_map.render",
                side_effect=KeyboardInterrupt,
            ),
            mock.patch.object(
                tempfile, "NamedTemporaryFile", return_value=recovery
            ),
            mock.patch.object(recovery, "write", side_effect=KeyboardInterrupt),
            mock.patch.object(pathlib.Path, "unlink", remove),
        ):
            status, stdout_bytes, err = self._cli(
                "Main.java", "-o", str(target), "--force", command="visualize"
            )
        self.assertEqual((status, stdout_bytes), (130, b""))
        self.assertNotIn("Recovered", err)
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual(previous.read_bytes(), b"prior")
        self.launch.assert_called_once()

    def test_zero_step_recovery(self) -> None:
        """Keeps output before the first snapshot without suggesting a retry."""
        self.response.update(
            status="stopped", complete=False, stopReason="timeout"
        )
        self.response["trace"]["steps"] = []
        status, stdout_bytes, err = self._cli(
            "Main.java", "-o", "frame.svg", command="visualize"
        )
        self.assertEqual((status, stdout_bytes), (3, b""))
        (saved,) = self.root.glob("*.trace.json")
        # A relative destination can produce a Windows short path on stderr.
        reported = err.partition("Recovered native trace at ")[2].partition(
            ". It may contain"
        )[0]
        self.assertTrue(saved.samefile(reported))
        self.assertNotIn("Retry:", err)
        self.assertNotIn("--allow-incomplete", err)
        trace = native.load(saved)
        self.assertEqual(trace.steps, ())
        self.assertEqual(trace.output("stdout"), "A")
        self.launch.assert_called_once()

    def test_missing_step(self) -> None:
        """Keeps a short capture and never retries an invalid step number."""
        status, stdout_bytes, err = self._cli(
            "Main.java", "--step", "12", "-o", "frame.svg", command="visualize"
        )
        self.assertEqual((status, stdout_bytes), (3, b""))
        self.assertIn("Retry: codevis render", err)
        self.assertNotIn("--step 12", err)
        (saved,) = self.root.glob("*.trace.json")
        status, stdout_bytes, _ = self._cli(
            str(saved), "--step", "12", command="render"
        )
        self.assertEqual((status, stdout_bytes), (2, b""))
        self.assertEqual(list(self.root.glob("*.trace.json")), [saved])
        self.launch.assert_called_once()

    def test_drawing_error(self) -> None:
        """Recovers one fresh trace on an interrupted or failed drawing."""
        for error, expected in [(KeyboardInterrupt(), 130), (OSError(), 3)]:
            with self.subTest(error=error):
                folder = self.root / str(expected)
                folder.mkdir()
                target = folder / "frame.svg"
                with mock.patch(
                    "codevis_renderer_memory_map.render", side_effect=error
                ):
                    status, stdout_bytes, err = self._cli(
                        "Main.java", "-o", str(target), command="visualize"
                    )
                self.assertEqual((status, stdout_bytes), (expected, b""))
                self.assertFalse(target.exists())
                self.assertIn("Retry: codevis render", err)
                (saved,) = folder.glob("*.trace.json")
                self.assertEqual(core.load(saved).output("stdout"), "A")
        self.assertEqual(self.launch.call_count, 2)

    def _trace_stdout(self, stream: io.TextIOBase) -> tuple[int, str]:
        """Traces into a controlled stdout with private recovery storage.

        Args:
            stream: Text stream whose binary buffer receives the trace.

        Returns:
            Exit status and diagnostic text.
        """
        error = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["codevis", "trace", "Main.java"]),
            mock.patch.object(tempfile, "tempdir", str(self.root)),
            contextlib.redirect_stdout(stream),
            contextlib.redirect_stderr(error),
        ):
            status = cli.main()
        return status, error.getvalue()

    def test_closed_pipe(self) -> None:
        """Recovers one complete native trace after the real reader closes."""
        previous = self.root / "codevis-existing.trace.json"
        previous.write_bytes(b"prior")
        token = self.root.name
        self.response["stdout"] = token
        self.response["trace"]["steps"][0]["stdout"] = token
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "w", encoding="utf-8") as pipe:
            status, error = self._trace_stdout(pipe)
            pipe.flush()  # Interpreter shutdown must not retry a failed flush.
        self.assertEqual(status, 3)
        self.assertIn("Trace delivery failed:", error)
        self.assertIn("source and input", error)
        self.assertEqual(previous.read_bytes(), b"prior")
        (saved,) = set(self.root.glob("*.trace.json")) - {previous}
        self.assertIn(str(saved), error)
        if os.name != "nt":
            self.assertEqual(saved.stat().st_mode & 0o077, 0)
        trace = native.load(saved)
        self.assertEqual(trace.output("stdout"), token)
        self.assertEqual(trace.completeness, "complete")
        self.assertEqual(trace.guest_outcome.kind, "success")
        self.assertIsNone(trace.stop_reason)
        self.launch.assert_called_once()

    def test_short_writes(self) -> None:
        """Finishes delivery when a stream accepts only a prefix per write."""
        sink = io.BytesIO()
        write = sink.write

        def short_write(output_bytes: bytes) -> int:
            """Accepts at most 31 bytes per call.

            Args:
                output_bytes: Remaining trace bytes.

            Returns:
                Number of bytes accepted.
            """
            return write(output_bytes[:31])

        with (
            io.TextIOWrapper(sink) as stream,
            mock.patch.object(sink, "write", side_effect=short_write),
        ):
            status, error = self._trace_stdout(stream)
            trace = native.loads(sink.getvalue())
        self.assertEqual(status, 0)
        self.assertEqual(trace.output("stdout"), "A")
        self.assertNotIn("Recovered", error)
        self.assertFalse(list(self.root.glob("*.trace.json")))
        self.launch.assert_called_once()

    def test_failed_flush(self) -> None:
        """Prevents a second flush from delivering bytes after a failure."""
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as received:
            with os.fdopen(writer, "w", buffering=65536) as pipe:
                with mock.patch.object(
                    pipe.buffer, "flush", side_effect=BlockingIOError("full")
                ):
                    status, error = self._trace_stdout(pipe)
                pipe.flush()
            self.assertEqual(received.read(), b"")
        self.assertEqual(status, 3)
        self.assertIn("Trace delivery failed: full", error)
        (saved,) = self.root.glob("*.trace.json")
        self.assertEqual(native.load(saved).output("stdout"), "A")
        self.launch.assert_called_once()

    def test_stalled_stdout(self) -> None:
        """Treats zero progress after a short write as a delivery failure."""
        for stalled in (None, 0):
            with (
                self.subTest(stalled=stalled),
                io.TextIOWrapper(io.BytesIO()) as stream,
                mock.patch.object(
                    stream.buffer, "write", side_effect=[7, stalled]
                ),
            ):
                status, error = self._trace_stdout(stream)
                self.assertEqual(status, 3)
                self.assertIn("Trace delivery failed:", error)
                (saved,) = self.root.glob("*.trace.json")
                self.assertEqual(native.load(saved).output("stdout"), "A")
                saved.unlink()
        self.assertEqual(self.launch.call_count, 2)

    def test_recovery_failure(self) -> None:
        """Distinguishes a delivery error from exhausted recovery options."""
        target = self.root / "prior.json"
        target.write_bytes(b"keep")
        with mock.patch(
            "tempfile.NamedTemporaryFile",
            side_effect=[
                OSError("cannot stage"),
                OSError("no adjacent space"),
                OSError("no temporary space"),
            ],
        ):
            status, stdout_bytes, error = self._cli(
                "Main.java", "-o", str(target), "--force"
            )
        self.assertEqual((status, stdout_bytes), (3, b""))
        self.assertIn("Trace delivery failed: cannot stage", error)
        self.assertIn("Recovery failed: no adjacent space", error)
        self.assertIn("Recovery failed: no temporary space", error)
        self.assertNotIn("Recovered native trace", error)
        self.assertNotIn("Retry:", error)
        self.assertEqual(target.read_bytes(), b"keep")
        self.assertFalse(list(self.root.glob("*.trace.json")))
        self.launch.assert_called_once()
