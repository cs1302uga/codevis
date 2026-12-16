"""Check close and interrupt boundaries with caller-owned adapters."""

import concurrent.futures
import contextlib
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from typing import Any
from unittest import mock

import codevis_core as core
import codevis_renderer_memory_map as maps

import codevis
from codevis import _preview


class _Tracer:
    """Records calls and holds selected jobs until released or cancelled.

    Attributes:
        calls: Source names recorded when each job begins.
        stopped: Running jobs that observed cancellation.
        other: Signals that the other job has started.
        release: Allows the other job to finish.
        running: Synchronizes the running job with the test before close.
    """

    def __init__(self) -> None:
        """Starts with no calls and separate gates for each session."""
        self.calls: list[str] = []
        self.stopped: list[str] = []
        self.other = threading.Event()
        self.release = threading.Event()
        self.running = threading.Barrier(5, timeout=10)

    def cache_identity(self, job: codevis.Job) -> codevis.CacheIdentity:
        """Identifies the synthetic tracer for reuse.

        Args:
            job: Text input already covered by the execution key.

        Returns:
            A fixed identity with no external dependencies.
        """
        return codevis.CacheIdentity("shared", "1", "none")

    def __call__(self, job: codevis.Job) -> codevis.TraceResult:
        """Blocks only the named jobs and reports a valid partial capture.

        Args:
            job: Synthetic job selected by its source text.

        Returns:
            A complete execution or an interrupted observation.

        Raises:
            AssertionError: The test failed to release a running job.
        """
        name = job.text or ""
        self.calls.append(name)
        if name == "other":
            self.other.set()
            if not self.release.wait(10):
                raise AssertionError("Other job never released")
        if name == "running":
            self.running.wait()
            if not codevis.cancellation_requested(timeout=10):
                raise AssertionError("Cancellation missing")
            self.stopped.append(name)
        stopped = codevis.cancellation_requested()
        trace = core.Trace(
            "java",
            (core.Snapshot((), {}),),
            completeness="incomplete" if stopped else "complete",
            stop_reason="cancelled" if stopped else None,
            guest_outcome=core.GuestOutcome()
            if stopped
            else core.GuestOutcome("success"),
            provenance={"text": name},
        )
        return codevis.TraceResult(
            trace, cache_identity=self.cache_identity(job)
        )


class SessionTest(unittest.TestCase):
    """Verifies cancellation ownership and publication through public calls."""

    def setUp(self) -> None:
        """Creates a fresh private cache and one reusable adapter."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = pathlib.Path(folder)
        self.cache = self.root / "cache"
        self.tracer = _Tracer()
        self.job = codevis.Job.from_text("ready")

    def _session(self, renderer: codevis.Renderer = maps) -> codevis.Session:
        """Opens a new owner of work with the shared caller's tracer.

        Args:
            renderer: Adapter used for drawing.

        Returns:
            A session that the test closes during teardown.
        """
        return self.enterContext(
            codevis.Session(
                tracer=self.tracer,
                cache="reuse",
                cache_dir=self.cache,
                renderer=renderer,
            )
        )

    def test_shared_close(self) -> None:
        """Keeps a hit, partial captures and a queued position in order."""
        first, second = self._session(), self._session()
        saved = first.trace(self.job)
        fresh = codevis.Job.from_text("fresh")
        running = codevis.Job.from_text("running")
        queued = codevis.Job.from_text("queued")
        other = codevis.Job.from_text("other")
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            try:
                separate = pool.submit(second.trace, other)
                self.assertTrue(self.tracer.other.wait(10))
                batch = pool.submit(
                    first.visualize_all,
                    [self.job, fresh, *[running] * 4, queued],
                )
                self.tracer.running.wait()
                first.close()
                first.close()
                results = batch.result(10)
                self.assertFalse(separate.done())
            finally:
                first.close()
                self.tracer.release.set()
            self.assertIsNone(separate.result(10).failure)
        self.assertEqual(len(results), 7)
        self.assertEqual(results[0].trace, saved.trace)
        self.assertIn("cancel", results[0].reason or "")
        self.assertIn("cancel", results[1].reason or "")
        assert results[1].render_result
        self.assertEqual(results[1].render_result.status, "skipped")
        retained = second.trace(fresh)
        self.assertTrue(retained.cached)
        self.assertEqual(retained.trace, results[1].trace)
        for result in results[2:]:
            assert result.trace_result
            self.assertEqual(result.trace_result.failure, "cancelled")
            self.assertIsNone(result.image)
        for result in results[2:6]:
            assert result.trace
            self.assertEqual(result.trace.stop_reason, "cancelled")
        self.assertIsNone(results[-1].trace)
        self.assertNotIn("queued", self.tracer.calls)
        self.assertIsNone(second.trace(queued).failure)
        self.assertFalse(codevis.cancellation_requested())
        with self.assertRaises(RuntimeError):
            first.trace(self.job)

    def test_global_cancellation(self) -> None:
        """Rejects unsafe overlap and releases exclusivity after each call."""

        class Global(_Tracer):
            """Can stop all work on the adapter only."""

            def breakpoints(self, job: codevis.Job) -> codevis.BreakpointResult:
                """Models a compile-only command under the same stop switch.

                Args:
                    job: Program to inspect.

                Returns:
                    No executable lines.
                """
                return codevis.BreakpointResult()

            def cancel_all(self) -> None:
                """Releases every outstanding call."""
                self.release.set()

        provider = Global()
        self.tracer = provider
        first, second = self._session(), self._session()
        other = codevis.Job.from_text("other")
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            try:
                pending = pool.submit(first.trace, other)
                self.assertTrue(self.tracer.other.wait(10))
                with self.assertRaisesRegex(
                    RuntimeError, "global cancellation"
                ):
                    second.trace(self.job)
                with self.assertRaisesRegex(
                    RuntimeError, "global cancellation"
                ):
                    second.breakpoints(self.job)
                with self.assertRaisesRegex(
                    RuntimeError, "global cancellation"
                ):
                    codevis.breakpoints(self.job, tracer=provider)
                self.assertEqual(self.tracer.calls, ["other"])
                self.assertFalse(self.tracer.release.is_set())
            finally:
                self.tracer.release.set()
            self.assertIsNone(pending.result(10).failure)
            self.assertIsNone(second.trace(self.job).failure)
            self.tracer.release.clear()
            self.tracer.other.clear()
            pending = pool.submit(
                second.trace, codevis.Job.from_text("other", args=["again"])
            )
            self.assertTrue(self.tracer.other.wait(10))
            first.close()
            self.assertFalse(self.tracer.release.is_set())
            second.close()
            self.assertTrue(self.tracer.release.is_set())
            self.assertEqual(pending.result(10).failure, "cancelled")

    def test_close_during_drawing(self) -> None:
        """Keeps earlier images and publishes captures on ordinary close."""
        renderer = mock.Mock()
        renderer.supports.return_value = True
        session = self._session(renderer=renderer)
        seen = []

        def draw(trace: core.Trace, **options: object) -> codevis.RenderResult:
            """Closes during the second drawing.

            Args:
                trace: Completed capture.
                **options: Requested display settings.

            Returns:
                A drawing that may finish too late.
            """
            seen.append(trace)
            if len(seen) == 2:
                self.assertEqual(codevis.inspect_cache(self.cache), ())
                session.close()
            return codevis.render(trace)

        renderer.render.side_effect = draw
        jobs = [self.job, codevis.Job.from_text("second")]
        first_result, second_result = session.visualize_all(jobs)
        self.assertIsNotNone(first_result.image)
        self.assertIs(second_result.trace, seen[1])
        self.assertIn("cancel", second_result.reason or "")
        self.assertIsNone(second_result.image)
        assert second_result.render_result
        self.assertEqual(second_result.render_result.status, "failed")
        self.assertEqual([first_result.trace, second_result.trace], seen)
        hits = self._session().trace_all(jobs)
        self.assertTrue(all(hit.cached for hit in hits))
        self.assertEqual([hit.trace for hit in hits], seen)
        self.assertEqual(len(self.tracer.calls), 2)
        renderer.close.assert_not_called()

    def test_interrupt_during_drawing(self) -> None:
        """Propagates the interrupt without publishing or writing recovery."""
        renderer = mock.Mock()
        renderer.supports.return_value = True
        session = self._session(renderer=renderer)
        other = codevis.Job.from_text("saved")
        original = session.trace(other)
        before = codevis.inspect_cache(self.cache)

        def interrupt(trace: core.Trace, **options: object) -> None:
            """Interrupts an eligible capture while its write is pending.

            Args:
                trace: Result passed directly to the renderer.
                **options: Display settings.

            Raises:
                KeyboardInterrupt: Simulated main-thread interrupt.
            """
            self.assertTrue(trace.cache_eligible)
            self.assertEqual(codevis.inspect_cache(self.cache), before)
            raise KeyboardInterrupt

        renderer.render.side_effect = interrupt
        with (
            contextlib.chdir(self.root),
            mock.patch.object(tempfile, "tempdir", str(self.root)),
            self.assertRaises(KeyboardInterrupt),
        ):
            session.visualize(self.job)
        self.assertEqual(list(self.root.iterdir()), [self.cache])
        self.assertEqual(codevis.inspect_cache(self.cache), before)
        with self.assertRaises(RuntimeError):
            session.trace(self.job)
        new, saved = self._session().trace_all([self.job, other])
        self.assertFalse(new.cached)
        self.assertTrue(saved.cached)
        self.assertEqual(saved.trace, original.trace)
        self.assertEqual(self.tracer.calls, ["saved", "ready", "ready"])

    def test_preflight(self) -> None:
        """Rejects invalid stop hooks and display options before execution."""
        invalid = mock.Mock(cancel_all=True)
        with self.assertRaisesRegex(TypeError, "cancel_all"):
            codevis.Session(tracer=invalid)
        invalid.assert_not_called()
        session = self._session()
        with self.assertRaises(ValueError):
            session.visualize_all([self.job], width=0)
        self.assertFalse(self.tracer.calls)
        self.assertFalse(self.cache.exists())

    def test_interrupt_waiting_for_workers(self) -> None:
        """Signals workers before joining them on a main-thread interrupt."""
        session = self._session()
        running = codevis.Job.from_text("running")

        def interrupt(futures: object) -> None:
            """Interrupts only after all workers are in their callbacks.

            Args:
                futures: Outstanding work submitted by this batch.

            Raises:
                KeyboardInterrupt: Simulated user interrupt.
            """
            self.tracer.running.wait()
            raise KeyboardInterrupt

        with (
            mock.patch.object(concurrent.futures, "as_completed", interrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            session.trace_all([running] * 4)
        self.assertEqual(self.tracer.stopped, ["running"] * 4)
        with self.assertRaises(RuntimeError):
            session.trace(self.job)
        self.assertEqual(codevis.inspect_cache(self.cache), ())

    def test_preview_close(self) -> None:
        """Stops and reaps the preview launcher without a JDK installed."""
        started = threading.Event()
        original = subprocess.Popen
        children = []

        def launch(command: list[str], **kwargs: Any) -> subprocess.Popen[Any]:
            """Replaces only the Java command with an idle Python process.

            Args:
                command: Actual launcher command or system cleanup command.
                **kwargs: Process settings passed by the preview.

            Returns:
                The real process for the preview to manage.
            """
            if command[0] != "test-java":
                return original(command, **kwargs)
            child = original(
                [sys.executable, "-I", "-c", "import time; time.sleep(20)"],
                **kwargs,
            )
            children.append(child)
            started.set()
            return child

        jar = self.root / "preview.jar"
        jar.write_bytes(b"test")
        engine = ("test-java", jar, [], dict(os.environ), "")
        with (
            mock.patch.object(_preview, "_engine", return_value=engine),
            mock.patch.object(subprocess, "Popen", launch),
            concurrent.futures.ThreadPoolExecutor(1) as pool,
            codevis.Session(jvm_limit=2) as session,
        ):
            pending = pool.submit(session.trace, self.job)
            self.assertTrue(started.wait(10))
            session.close()
            self.assertEqual(pending.result(10).failure, "cancelled")
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)

        started.clear()
        queued = threading.Event()
        with (
            mock.patch.object(_preview, "_engine", return_value=engine),
            mock.patch.object(subprocess, "Popen", launch),
            concurrent.futures.ThreadPoolExecutor(2) as pool,
            codevis.Session(jvm_limit=3) as session,
        ):
            listing = pool.submit(session.breakpoints, self.job)
            self.assertTrue(started.wait(10))
            # Observe contention on the actual pair held by discovery.
            assert session._budget and session._budget._pairs
            pairs = session._budget._pairs
            acquire = pairs.acquire

            def wait(timeout: float) -> bool:
                """Records a blocked attempt before closing the session.

                Args:
                    timeout: Admission polling interval in seconds.

                Returns:
                    Whether a pair became available.
                """
                obtained = acquire(timeout=timeout)
                if not obtained:
                    queued.set()
                return obtained

            with mock.patch.object(pairs, "acquire", wait):
                batch = pool.submit(session.trace_all, [self.job] * 2)
                self.assertTrue(queued.wait(10))
                session.close()
                self.assertEqual(listing.result(10).failure, "cancelled")
                self.assertEqual(
                    [r.failure for r in batch.result(10)], ["cancelled"] * 2
                )
                self.assertTrue(pairs.acquire(timeout=0))
                pairs.release()
        self.assertEqual(len(children), 2)
        self.assertIsNotNone(children[-1].returncode)
