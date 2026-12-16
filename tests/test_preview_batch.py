"""Verify ordered batch results and reuse with synthetic jobs."""

import concurrent.futures
import contextlib
import dataclasses
import errno
import multiprocessing
import multiprocessing.connection
import os
import pathlib
import tempfile
import threading
import unittest
from collections.abc import Callable, Generator
from unittest import mock

import codevis_core as core

import codevis
from codevis import _cache

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class _Recorder:
    """Records the exact job dispatched and gives each execution a token.

    Attributes:
        calls: Jobs received in dispatch order, including repeated inputs.
    """

    def __init__(self, prefix: str = "") -> None:
        """Starts with no executions and one stable input fingerprint.

        Args:
            prefix: Distinguishes observations made by different processes.
        """
        self._prefix = prefix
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
            token = f"{self._prefix}{len(self.calls)}"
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


@contextlib.contextmanager
def _nonblocking() -> Generator[None]:
    """Makes the real storage lock report contention immediately.

    Yields:
        Control with only the operating system's lock wait mode changed.
    """
    if os.name == "nt":
        mode = mock.patch.object(msvcrt, "LK_LOCK", msvcrt.LK_NBLCK)
    else:
        mode = mock.patch.object(
            fcntl, "LOCK_EX", fcntl.LOCK_EX | fcntl.LOCK_NB
        )
    with mode:
        yield


def _change_cache(
    cache: pathlib.Path,
    key: str | None,
    events: multiprocessing.connection.Connection,
) -> None:
    """Reports a blocked write, then waits normally for selection to finish.

    Args:
        cache: Directory shared with the selecting process.
        key: Entry to remove, or None to refresh A and then B.
        events: Pipe for contention and completed changes in order.
    """
    lock = _cache._locked

    @contextlib.contextmanager
    def observe(directory: pathlib.Path) -> Generator[None]:
        """Tries the writer's actual lock before falling back to waiting.

        Args:
            directory: Versioned cache directory.

        Yields:
            Control with the writer holding the lock.

        Raises:
            OSError: Locking failed for a reason other than contention.
        """
        with contextlib.ExitStack() as stack:
            try:
                with _nonblocking():
                    stack.enter_context(lock(directory))
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                events.send("blocked")
                stack.enter_context(lock(directory))
            yield

    with events, mock.patch.object(_cache, "_locked", observe):
        if key is not None:
            events.send(codevis.remove_cache_entry(cache, key))
            return
        with codevis.Session(
            tracer=_Recorder("new-"), cache="refresh", cache_dir=cache
        ) as session:
            for name in ("A", "B"):
                result = session.trace(codevis.Job.from_text(name))
                events.send((name, result.diagnostics))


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
        first, last = (codevis.Job.from_text(name) for name in ("A", "B"))
        executor = concurrent.futures.ThreadPoolExecutor
        submit = executor.submit

        def dispatch(
            pool: concurrent.futures.ThreadPoolExecutor,
            execute: Callable[..., codevis.TraceResult],
            *args: object,
        ) -> concurrent.futures.Future[codevis.TraceResult]:
            """Deletes both hits before the first miss can start.

            Args:
                pool: Session worker pool.
                execute: Prepared execution.
                *args: Arguments submitted to the worker.

            Returns:
                The real worker future.
            """
            if not removed:
                with _nonblocking():
                    removed.append(codevis.clear_cache(self.cache))
            return submit(pool, execute, *args)

        removed = []
        with codevis.Session(
            tracer=self.tracer, cache="reuse", cache_dir=self.cache
        ) as session:
            first_result, second_result = (
                session.trace(first),
                session.trace(last),
            )
            with mock.patch.object(executor, "submit", dispatch):
                results = session.trace_all([self.job, first, self.job, last])
        self.assertEqual(removed, [2])
        self.assertEqual(self.tracer.calls, [first, last, self.job, self.job])
        self.assertEqual([r.cached for r in results], [False, True] * 2)
        self.assertEqual(results[1].trace, first_result.trace)
        self.assertEqual(results[3].trace, second_result.trace)
        self.assertNotEqual(results[0].trace, results[2].trace)

    def test_overlapping_refresh(self) -> None:
        """Retains both original hits while a writer refreshes both keys."""
        self._race_selection(should_remove=False)

    def test_overlapping_removal(self) -> None:
        """Retains the selected entry even when the next batch must miss."""
        self._race_selection(should_remove=True)

    def _race_selection(self, *, should_remove: bool) -> None:
        """Requires real lock contention between the two successful reads.

        Args:
            should_remove: Delete A or publish replacements for A and B.
        """
        jobs = [codevis.Job.from_text(name) for name in ("A", "B")]
        with codevis.Session(
            tracer=self.tracer, cache="reuse", cache_dir=self.cache
        ) as session:
            first = session.trace(jobs[0])
            key = (
                codevis.inspect_cache(self.cache)[0].key
                if should_remove
                else None
            )
            second = session.trace(jobs[1])
        self.tracer.calls.clear()
        context = multiprocessing.get_context("spawn")
        events, sender = context.Pipe(duplex=False)
        writer = context.Process(
            target=_change_cache, args=(self.cache, key, sender)
        )
        read = _cache._read
        original = [first.trace, second.trace]
        selected = []

        def select(
            path: pathlib.Path, identity: codevis.CacheIdentity
        ) -> codevis.TraceResult | None:
            """Pauses after selecting A until a writer tries the same lock.

            Args:
                path: Selected entry.
                identity: Expected build and inputs.

            Returns:
                The unmodified lookup result.
            """
            result = read(path, identity)
            selected.append(result.trace if result else None)
            if len(selected) == 1:
                self.assertEqual(selected, [first.trace])
                writer.start()
                sender.close()
                self.assertTrue(events.poll(15), "No writer attempt")
                self.assertEqual(events.recv(), "blocked")
            return result

        with events, sender:
            try:
                with (
                    mock.patch.object(_cache, "_read", select),
                    mock.patch.object(
                        _cache, "_locked", wraps=_cache._locked
                    ) as lock,
                    codevis.Session(
                        tracer=self.tracer, cache="reuse", cache_dir=self.cache
                    ) as session,
                ):
                    hits = session.trace_all(jobs)
                lock.assert_called_once()
                self.assertEqual(selected, original)
                writer.join(15)
                self.assertEqual(writer.exitcode, 0)
                if should_remove:
                    self.assertIs(events.recv(), True)
                else:
                    self.assertEqual(events.recv(), ("A", ()))
                    self.assertEqual(events.recv(), ("B", ()))
            finally:
                if writer.is_alive():
                    writer.terminate()
                    writer.join()
                writer.close()
        self.assertFalse(self.tracer.calls)
        self.assertTrue(all(hit.cached for hit in hits))
        self.assertEqual([hit.trace for hit in hits], original)
        with codevis.Session(
            tracer=self.tracer, cache="reuse", cache_dir=self.cache
        ) as session:
            first_result, second_result = session.trace_all(jobs)
        self.assertTrue(second_result.cached)
        if should_remove:
            self.assertFalse(first_result.cached)
            self.assertEqual(self.tracer.calls, jobs[:1])
            self.assertEqual(second_result.trace, second.trace)
        else:
            self.assertTrue(first_result.cached)
            self.assertFalse(self.tracer.calls)
            self.assertEqual(
                [
                    r.trace.provenance["token"]
                    for r in (first_result, second_result)
                    if r.trace
                ],
                ["new-1", "new-2"],
            )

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

    def _reverse_pair(self, should_fail_second: bool) -> None:
        """Delays position one until position two's future has finished.

        Args:
            should_fail_second: Prevent publication of the second result.
        """
        jobs = (self.job, dataclasses.replace(self.job))
        self.assertEqual(*jobs)
        self.assertIsNot(*jobs)
        cache = self.cache / str(should_fail_second)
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
                elif should_fail_second:
                    result = dataclasses.replace(
                        result, failure="tracer_failure"
                    )
                return result

        executor = concurrent.futures.ThreadPoolExecutor
        submit = executor.submit

        def observe(
            pool: concurrent.futures.ThreadPoolExecutor,
            execute: Callable[..., codevis.TraceResult],
            *args: object,
        ) -> concurrent.futures.Future[codevis.TraceResult]:
            """Observes real finished futures before releasing position one.

            Args:
                pool: Session worker pool.
                execute: Prepared execution.
                *args: Arguments submitted to the worker.

            Returns:
                The original future.
            """
            future = submit(pool, execute, *args)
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
        self.assertEqual(bool(results[1].failure), should_fail_second)
        with codevis.Session(
            tracer=recorder, cache="reuse", cache_dir=cache
        ) as session:
            hit = session.trace(self.job)
        self.assertTrue(hit.cached)
        self.assertEqual(
            hit.trace, results[0 if should_fail_second else 1].trace
        )
        self.assertEqual(len(recorder.calls), 2)
