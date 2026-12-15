"""Verify ordered batch results and reuse with synthetic jobs."""

import concurrent.futures
import dataclasses
import os
import pathlib
import tempfile
import threading
import unittest
from collections.abc import Callable
from unittest import mock

import codevis_core as core

import codevis


class _Recorder:
    """Records the exact job dispatched and gives each execution a token."""

    def __init__(self) -> None:
        """Starts with no executions and one stable input fingerprint."""
        self.calls: list[codevis.Job] = []
        self._lock = threading.Lock()

    def cache_identity(self, job: codevis.Job) -> codevis.CacheIdentity:
        """Identifies a deterministic build with no additional inputs.

        Args:
            job: A request already covered by the integrated cache key.

        Returns:
            The build and input identity shared by the examples.
        """
        return codevis.CacheIdentity("producer", "adapter", "no dependencies")

    def __call__(self, job: codevis.Job) -> codevis.TraceResult:
        """Records a dispatch independently of where the result is returned.

        Args:
            job: Request whose object identity distinguishes equal inputs.

        Returns:
            A complete capture carrying the token for this dispatch.
        """
        with self._lock:
            self.calls.append(job)
            token = str(len(self.calls))
        trace = core.Trace(
            "java",
            (core.Snapshot((), {}),),
            completeness="complete",
            guest_outcome=core.GuestOutcome("success"),
            provenance={"token": token, "text": job.text or ""},
        )
        return codevis.TraceResult(
            trace, cache_identity=self.cache_identity(job)
        )


class BatchTest(unittest.TestCase):
    """Checks batch outcomes and what a subsequent session can reuse."""

    def setUp(self) -> None:
        """Creates an unused cache location and a counting tracer."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.cache = pathlib.Path(folder) / "cache"
        self.tracer = _Recorder()
        self.job = codevis.Job.from_text("same")

    def test_invalid_batch(self) -> None:
        """Rejects a bad final request before selection or dispatch."""
        with codevis.Session(
            tracer=self.tracer, cache="reuse", cache_dir=self.cache
        ) as session:
            with self.assertRaises(TypeError):
                session.trace_all([self.job, "bad"])  # ty: ignore[invalid-argument-type]
            self.assertEqual(session.trace_all([]), ())
        self.assertFalse(self.cache.exists())
        self.assertFalse(self.tracer.calls)
        with self.assertRaises(RuntimeError):
            session.trace(self.job)

    def test_order(self) -> None:
        """Checks distinct requests and a later batch of hits in a new order."""
        names = ("first", "second", "third")
        jobs = [codevis.Job.from_text(name) for name in names]
        with codevis.Session(
            tracer=self.tracer, cache="reuse", cache_dir=self.cache
        ) as session:
            fresh = session.trace_all(jobs)
            hits = session.trace_all(jobs[::-1])
        self.assertEqual(
            tuple(r.trace.provenance["text"] for r in fresh if r.trace), names
        )
        self.assertTrue(all(r.cached for r in hits))
        self.assertEqual(
            [r.trace for r in hits], [r.trace for r in fresh[::-1]]
        )
        self.assertEqual(len(self.tracer.calls), 3)

    def test_mixed(self) -> None:
        """Keeps input order and selects hits before starting misses."""
        other = codevis.Job.from_text("other")
        with codevis.Session(
            tracer=self.tracer, cache="reuse", cache_dir=self.cache
        ) as session:
            previous = session.trace(other)
            results = session.trace_all([self.job, other, self.job, other])
        self.assertEqual(len(self.tracer.calls), 3)
        self.assertEqual([r.cached for r in results], [False, True] * 2)
        self.assertEqual(results[1].trace, previous.trace)
        self.assertEqual(results[3].trace, previous.trace)
        self.assertNotEqual(results[0].trace, results[2].trace)

    def test_modes(self) -> None:
        """Executes repeated instances independently in off and refresh."""
        for mode in ("off", "refresh", "refresh"):
            with codevis.Session(
                tracer=self.tracer, cache=mode, cache_dir=self.cache
            ) as session:
                results = session.trace_all([self.job] * 3)
            self.assertFalse(any(r.cached for r in results))
            tokens = {r.trace.provenance["token"] for r in results if r.trace}
            self.assertEqual(len(tokens), 3)
            if mode == "off":
                self.assertFalse(self.cache.exists())
        self.assertEqual(len(self.tracer.calls), 9)

    def test_duplicates(self) -> None:
        """Forces reversed completion and checks the published result."""
        for fail_second in (False, True):
            with self.subTest(fail_second=fail_second):
                self._reverse_pair(fail_second)

    def _reverse_pair(self, fail_second: bool) -> None:
        """Delays position one until position two's future has finished.

        Args:
            fail_second: Make the second result ineligible for publication.
        """
        jobs = (self.job, dataclasses.replace(self.job))
        self.assertEqual(*jobs)
        self.assertIsNot(*jobs)
        cache = self.cache / str(fail_second)
        overlap = threading.Barrier(2, timeout=10)
        finished = threading.Event()
        completion = []
        recorder = self.tracer
        recorder.calls.clear()

        class Pair(_Recorder):
            """Ties tokens to actual dispatches regardless of start order."""

            def __call__(self, job: codevis.Job) -> codevis.TraceResult:
                """Holds the first execution until the second completes.

                Args:
                    job: One of two equal requests.

                Returns:
                    An identifiable success or an ordinary capture failure.

                Raises:
                    AssertionError: The second execution never finished.
                """
                result = recorder(job)
                overlap.wait()
                if job is jobs[0]:
                    if not finished.wait(10):
                        raise AssertionError("No witnessed reversal")
                elif fail_second:
                    result = dataclasses.replace(
                        result, failure="tracer_failure"
                    )
                return result

        executor = concurrent.futures.ThreadPoolExecutor
        submit = executor.submit

        def observe(
            pool: concurrent.futures.ThreadPoolExecutor,
            execute: Callable[[], codevis.TraceResult],
        ) -> concurrent.futures.Future[codevis.TraceResult]:
            """Observes real finished futures before releasing position one.

            Args:
                pool: Session worker pool.
                execute: Prepared execution.

            Returns:
                The original future.
            """
            future = submit(pool, execute)
            future.add_done_callback(record)
            return future

        def record(
            future: concurrent.futures.Future[codevis.TraceResult],
        ) -> None:
            """Records the actual completion order.

            Args:
                future: A worker that has returned its result.
            """
            completion.append(future.result().trace)
            finished.set()

        with (
            mock.patch.object(executor, "submit", observe),
            mock.patch("os.replace", wraps=os.replace) as publish,
            codevis.Session(
                tracer=Pair(), cache="reuse", cache_dir=cache
            ) as session,
        ):
            results = session.trace_all(jobs)
        publish.assert_called_once()
        self.assertEqual(len(recorder.calls), 2)
        expected = {id(job): str(i) for i, job in enumerate(recorder.calls, 1)}
        tokens = [expected[id(job)] for job in jobs]
        self.assertEqual(
            [trace.provenance["token"] for trace in completion], tokens[::-1]
        )
        actual = [r.trace.provenance["token"] for r in results if r.trace]
        self.assertEqual(actual, tokens)
        self.assertNotEqual(actual[::-1], tokens)
        self.assertFalse(any(r.cached for r in results))
        self.assertEqual(bool(results[1].failure), fail_second)
        with codevis.Session(
            tracer=recorder, cache="reuse", cache_dir=cache
        ) as session:
            hit = session.trace(self.job)
        self.assertTrue(hit.cached)
        self.assertEqual(hit.trace, results[0 if fail_second else 1].trace)
        self.assertEqual(len(recorder.calls), 2)
