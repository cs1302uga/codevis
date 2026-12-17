"""Adapt standalone Java executions and verify explicit cache inputs."""

import dataclasses
import functools
import hashlib
import importlib.metadata
import json
import os
import pathlib
import sys
from collections.abc import Callable
from typing import cast

import codevis_core as core
import codevis_tracer_java as tracer
from codevis_core import java

from codevis import _build, _jobs


@dataclasses.dataclass(frozen=True)
class Adapter:
    """Binds the worker heap to one integrated session.

    Attributes:
        worker_heap_mib: Declaration worker heap maximum in MiB.
    """

    worker_heap_mib: int = 512

    def __call__(
        self,
        job: _jobs.Job,
        *,
        breakpoints: tuple[int | str, ...] | None = None,
    ) -> _jobs.TraceResult:
        """Adapts one execution and retains its separate v1 job evidence.

        Args:
            job: Integrated source, input, arguments and tracing limits.
            breakpoints: Selected locations, or None for chronological tracing.

        Returns:
            Native observations and the job facts needed for later delivery.

        Raises:
            ValueError: Invalid settings or malformed observations.
            TypeError: Invalid source options or result fields.
            OSError: A source or the selected JDK is unavailable.
        """
        settings = tracer.SessionOptions(worker_heap_mib=self.worker_heap_mib)
        return _execute(_request(job, breakpoints), settings)

    def breakpoints(self, job: _jobs.Job) -> _jobs.BreakpointResult:
        """Compiles the named sources without starting a worker or guest.

        Args:
            job: Integrated request with resolved source and compiler limits.

        Returns:
            Executable locations or diagnostics from the compiler.

        Raises:
            ValueError: Invalid source options or JDK configuration.
            OSError: A source or executable is unavailable.
        """
        options = job.options
        request = tracer.Job(
            source=job.text,
            paths=job.files,
            main_class=job.main_class,
            options=tracer.TraceOptions(
                compiler_heap_mib=options.compiler_heap_mib,
                source_roots=options.source_roots,
                max_source_bytes=options.max_source_bytes,
                max_source_files=options.max_source_files,
            ),
        )
        with tracer.Session(_cancel=_jobs._cancellation.get()) as session:
            try:
                locations = session.breakpoints(request)
            except tracer.DiscoveryError as exc:
                return _jobs.BreakpointResult(
                    diagnostics=exc.result.diagnostics,
                    failure=exc.result.reason,
                )
        return _jobs.BreakpointResult(
            tuple(_jobs.Breakpoint(loc.file, loc.line) for loc in locations)
        )


trace = Adapter()


def _request(
    job: _jobs.Job, breakpoints: tuple[int | str, ...] | None
) -> tracer.Job:
    """Resolves the root options into one standalone submission.

    Args:
        job: Integrated request.
        breakpoints: Selected locations, or None for chronological tracing.

    Returns:
        A standalone job with the original ordered source paths.

    Raises:
        ValueError: An invalid option was supplied.
        TypeError: A source option has an invalid type.
    """
    limits = dataclasses.asdict(job.options)
    options = tracer.TraceOptions(
        **limits,
        all_breakpoints=breakpoints is None,
        breakpoints=breakpoints or (),
        remove_main_args=True,
        type_style="simple",
    )
    return tracer.Job(
        source=job.text,
        paths=job.files,
        main_class=job.main_class,
        stdin=job.stdin,
        args=tuple(job.args),
        options=options,
    )


def _execute(
    request: tracer.Job, settings: tracer.SessionOptions
) -> _jobs.TraceResult:
    """Executes one request and preserves the submitted source evidence.

    Args:
        request: Standalone job.
        settings: Worker limit and optional pinned JDK.

    Returns:
        Adapted observations and the original job facts.

    Raises:
        ValueError: Invalid JDK or malformed observations.
        TypeError: Invalid result fields.
        OSError: An input or executable is unavailable.
    """
    with tracer.Session(settings, _cancel=_jobs._cancellation.get()) as session:
        result = session.trace(request)
    adapted = java.adapt(cast(java.Result, result))
    return _jobs.TraceResult(
        adapted.trace,
        adapted.diagnostics,
        result.reason,
        _java_facts=result._replace(capture=None),
    )


def _sources(job: _jobs.Job) -> tuple[str, ...] | None:
    """Hashes explicit UTF-8 units in submission order within source limits.

    Args:
        job: Integrated request before source discovery.

    Returns:
        One digest per input, or None for a nonregular or oversized input.

    Raises:
        OSError: A named file is unavailable.
    """
    remaining_bytes = job.options.max_source_bytes
    max_files = job.options.max_source_files
    if job.text is not None:
        source_bytes = job.text.encode()
        if remaining_bytes is not None and len(source_bytes) > remaining_bytes:
            return None
        return (hashlib.sha256(source_bytes).hexdigest(),)
    if max_files is not None and len(job.files) > max_files:
        return None
    digests = []
    for path in job.files:
        if not path.is_file():
            return None
        with path.open("rb") as stream:
            if remaining_bytes is None:
                digests.append(
                    hashlib.file_digest(stream, "sha256").hexdigest()
                )
                continue
            source_bytes = stream.read(remaining_bytes + 1)
        remaining_bytes -= len(source_bytes)
        if remaining_bytes < 0:
            return None
        digests.append(hashlib.sha256(source_bytes).hexdigest())
    return tuple(digests)


def _producer() -> list[pathlib.Path]:
    """Finds the installed tracer, declaration parser and worker bridge.

    Returns:
        Files identifying the producer and its Python interpreter.

    Raises:
        OSError: A required build component cannot be identified.
        importlib.metadata.PackageNotFoundError: JPype is missing.
    """
    package = pathlib.Path(tracer.__file__).parent
    parsers = list(package.glob("javaparser-core-*.jar"))
    bridge = importlib.metadata.distribution("JPype1")
    paths = sorted(
        pathlib.Path(entry.locate())
        for entry in bridge.files or ()
        if entry.suffix in {".py", ".jar", ".so", ".pyd"}
    )
    if (
        len(parsers) != 1
        or not any(path.suffix in {".so", ".pyd"} for path in paths)
        or not any(path.suffix == ".jar" for path in paths)
    ):
        raise OSError("Incomplete Java parser installation")
    return [
        pathlib.Path(sys.executable),
        *sorted(package.glob("*.py")),
        *parsers,
        *paths,
    ]


def prepare(
    job: _jobs.Job,
    worker_heap_mib: int,
) -> tuple[_jobs.CacheIdentity | None, Callable[[], _jobs.TraceResult]]:
    """Matches explicit sources and verifies their consumption on a miss.

    Args:
        job: Integrated chronological request with caching enabled.
        worker_heap_mib: Fixed declaration worker heap maximum in MiB.

    Returns:
        Lookup identity and execution, or a fresh-only execution when the
        selected installation or dependency set cannot be verified.

    Raises:
        ValueError: An invalid option was supplied.
        TypeError: A source option has an invalid type.
    """
    request = _request(job, None)
    defaults = tracer.SessionOptions(worker_heap_mib=worker_heap_mib)
    fresh = functools.partial(_execute, request, defaults)
    environment = os.environ.copy()
    home = environment.get("JAVA_HOME")
    if (
        not home
        or job.options.source_roots
        or any(
            environment.get(name)
            for name in (
                "JAVA_TOOL_OPTIONS",
                "JDK_JAVA_OPTIONS",
                "JDK_JAVAC_OPTIONS",
                "_JAVA_OPTIONS",
            )
        )
    ):
        return None, fresh
    try:
        sources = _sources(job)
        if sources is None:
            return None, fresh
        jdk = pathlib.Path(home).resolve(strict=True)
        settings = tracer.SessionOptions(
            jdk_home=jdk, worker_heap_mib=worker_heap_mib
        )
        suffix = ".exe" if os.name == "nt" else ""
        library = {
            "win32": "bin/server/jvm.dll",
            "darwin": "lib/server/libjvm.dylib",
        }.get(sys.platform, "lib/server/libjvm.so")
        runtime = [
            jdk / "release",
            jdk / "bin" / ("java" + suffix),
            jdk / "bin" / ("javac" + suffix),
            jdk / "lib/modules",
            jdk / library,
        ]
        producer = _producer()
        adapter = [
            pathlib.Path(__file__),
            *sorted(pathlib.Path(core.__file__).parent.glob("*.py")),
        ]
        builds = [*runtime, *producer, *adapter]
        before = _build.stamps(builds)
        inputs = [
            settings.resolve(request.options),
            _build.fingerprint(runtime),
            environment,
            [str(path.resolve(strict=True)) for path in job.files],
            sources,
        ]
        identity = _jobs.CacheIdentity(
            _build.fingerprint(producer),
            _build.fingerprint(adapter),
            hashlib.sha256(
                json.dumps(inputs, sort_keys=True, default=str).encode()
            ).hexdigest(),
        )
        if _build.stamps(builds) != before:
            return None, fresh
    except OSError, importlib.metadata.PackageNotFoundError:
        return None, fresh

    def execute() -> _jobs.TraceResult:
        """Verifies the actual submission even if a changed file reverted.

        Returns:
            Fresh observations with an identity only for matching inputs.

        Raises:
            OSError: An input or executable is unavailable.
            ValueError: Invalid JDK or malformed observations.
            TypeError: Invalid result fields.
        """
        result = _execute(request, settings)
        facts = result._java_facts
        if result.failure or facts is None or environment != os.environ:
            return result
        context = facts.context
        # A single file can contain several marked units. Its original
        # text survives intact in code. Multiple files retain their order.
        if len(sources) == 1:
            if context.code is None:
                return result
            units = (context.code,)
        elif context.sources is not None:
            units = tuple(context.sources.values())
        else:
            return result
        consumed = tuple(
            hashlib.sha256(unit.encode()).hexdigest() for unit in units
        )
        try:
            if consumed == sources and _build.stamps(builds) == before:
                return dataclasses.replace(result, cache_identity=identity)
        except OSError:
            pass
        return result

    return identity, execute
