"""Match and publish complete executions in a caller's private directory."""

import contextlib
import dataclasses
import functools
import hashlib
import json
import os
import pathlib
import re
import stat
import tempfile
from collections.abc import Callable, Generator, Sequence
from typing import Literal

import codevis_tracer_java as java
from codevis_core import GuestOutcome, native

from codevis import _jobs, _preview, _standalone

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_KEY = re.compile(r"[0-9a-f]{64}")
_INVALID = (ValueError, TypeError, KeyError, RecursionError, OverflowError)


@dataclasses.dataclass(frozen=True)
class CacheEntry:
    """Metadata about one stored execution without its private contents.

    Attributes:
        key: Full lowercase SHA-256 execution key.
        size_bytes: File length including checksum and metadata.
        status: Whether the record decodes, is invalid or cannot be read.
    """

    key: str
    size_bytes: int
    status: Literal["valid", "invalid", "unreadable"]


def _root(cache_dir: _jobs.PathInput) -> pathlib.Path:
    """Resolves the reserved directory within caller-selected storage.

    Args:
        cache_dir: Private parent directory.

    Returns:
        Absolute location of this version's entries.

    Raises:
        ValueError: No directory was specified.
    """
    if not cache_dir:
        raise ValueError("Specify a cache directory")
    return pathlib.Path(cache_dir).absolute() / "codevis-v1"


def _key(job: _jobs.Job, identity: _jobs.CacheIdentity) -> str:
    """Hashes resolved execution settings without storing the key inputs.

    Args:
        job: Validated request including inherited defaults.
        identity: Exact builds and adapter-specific input fingerprint.

    Returns:
        A deterministic SHA-256 key for this execution.
    """
    settings = {
        "identity": vars(identity),
        "cwd": os.getcwd(),
        "files": [str(p) for p in job.files],
        "text": job.text,
        "main": job.main_class,
        "args": job.args,
        "stdin": job.stdin,
        "options": dataclasses.asdict(job.options),
    }
    settings_bytes = json.dumps(settings, default=str, sort_keys=True).encode()
    return hashlib.sha256(settings_bytes).hexdigest()


@contextlib.contextmanager
def _locked(directory: pathlib.Path) -> Generator[None]:
    """Serializes selection and publication without locking a running guest.

    Args:
        directory: Reserved versioned subdirectory of caller-selected storage.

    Yields:
        Control while holding the directory lock.

    Raises:
        OSError: The directory is unsafe or the lock is unavailable.
    """
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory_stat = directory.lstat()
    if (
        directory.is_symlink()
        or directory.is_junction()
        or (
            os.name != "nt"
            and (
                directory_stat.st_uid != os.getuid()
                or directory_stat.st_mode & 0o077
            )
        )
    ):
        raise OSError("Expected a private cache directory")
    lock_path = directory / "lock"
    if lock_path.is_symlink():
        raise OSError("Expected a regular lock file")
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _read(
    path: pathlib.Path, identity: _jobs.CacheIdentity
) -> _jobs.TraceResult | None:
    """Reads a complete entry while the caller holds the selection lock.

    Args:
        path: Entry named by the execution key.
        identity: Current matching producer, adapter and inputs.

    Returns:
        The original observations and notices, or None for an absent entry.

    Raises:
        OSError: Storage cannot be read.
        ValueError: An entry is damaged, misplaced or ineligible.
    """
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise OSError("Expected a regular cache entry")
        entry_bytes = path.read_bytes()
    except FileNotFoundError:
        return None
    return _decode(path, entry_bytes, identity)


def _can_reuse_labels(quality: str | None, diagnostics: Sequence[str]) -> bool:
    """Checks label quality in addition to the adapter's input attestation.

    Args:
        quality: Original label assessment, if analysis ran.
        diagnostics: Messages preserved for the next caller.

    Returns:
        Whether the request can qualify under the verified identity.
    """
    return quality in (None, "resolved") or (
        quality == "unsupported" and bool(diagnostics)
    )


def _java_facts(record: dict, outcome: GuestOutcome) -> java.Result:
    """Restores the original request evidence without a second recording.

    Args:
        record: Named result and context fields from the cache entry.
        outcome: Termination evidence from the matching native trace.

    Returns:
        Job evidence for the separately stored native trace.

    Raises:
        KeyError: A required export field is missing.
        TypeError: A field has the wrong shape.
        ValueError: The record conflicts with a reusable execution.
    """
    context = record["context"]
    if not isinstance(context, dict):
        raise TypeError("Invalid cached Java context")
    for name in java.Context._fields:
        if name not in context:
            raise KeyError(name)
    if (
        record["status"] != "completed"
        or record["reason"] is not None
        or record["phase"] != "trace"
        or not isinstance(record["diagnostics"], list)
        or not isinstance(context["args"], list)
    ):
        raise ValueError("Invalid cached Java job")
    context["args"] = tuple(context["args"])
    return java.Result(
        status=record["status"],
        reason=record["reason"],
        phase=record["phase"],
        diagnostics=tuple(record["diagnostics"]),
        context=java.Context(**context),
        label_quality=record["label_quality"],
        capture=None,
        guest_outcome=(outcome.kind, outcome.exception_type),
        guest_exit_code=outcome.exit_code,
    )


def _decode(
    path: pathlib.Path, entry_bytes: bytes, identity: _jobs.CacheIdentity | None
) -> _jobs.TraceResult:
    """Checks a retained record without running or resolving its guest.

    Args:
        path: Entry location bound to the checksum.
        entry_bytes: Complete stored bytes.
        identity: Matching builds and inputs, absent for inspection.

    Returns:
        A decoded eligible result.

    Raises:
        ValueError: The checksum, trace or eligibility check failed.
        KeyError: Required metadata is missing.
        TypeError: A record has the wrong shape.
    """
    checksum, _, payload = entry_bytes.partition(b"\n")
    if checksum != _checksum(path, payload):
        raise ValueError("Cache checksum mismatch")
    entry = json.loads(payload)
    trace = native.loads(entry["trace"])
    notices = entry["diagnostics"]
    modern = entry.get("modern")
    if (
        not trace.cache_eligible
        or not isinstance(notices, list)
        or not all(isinstance(n, str) for n in notices)
        or not isinstance(modern, str | None)
    ):
        raise ValueError("Invalid cache entry")
    facts = None
    if "java" in entry:
        record = entry["java"]
        if not isinstance(record, dict) or not _can_reuse_labels(
            record.get("label_quality"), notices
        ):
            raise ValueError("Invalid cached Java label quality")
        try:
            facts = _java_facts(record, trace.guest_outcome)
        except KeyError as error:
            # A missing export detail cannot invalidate a native hit.
            notices.append(f"Missing cached Java job field: {error}")
    return _jobs.TraceResult(
        trace,
        tuple(notices),
        cached=True,
        cache_identity=identity,
        _modern=modern.encode() if modern is not None else None,
        _java_facts=facts,
    )


def _checksum(path: pathlib.Path, payload: bytes) -> bytes:
    """Binds a complete entry to its execution key.

    Args:
        path: Entry named by the execution key.
        payload: Serialized result.

    Returns:
        Hex digest of the name and result bytes.
    """
    digest = hashlib.sha256(path.name.encode())
    digest.update(payload)
    return digest.hexdigest().encode()


def _write(path: pathlib.Path, result: _jobs.TraceResult) -> None:
    """Publishes a private file only after the entire result has been written.

    Args:
        path: Destination for this key.
        result: Verified fresh execution with complete capture.

    Raises:
        OSError: The private entry could not be published.
        ValueError: The capture cannot be encoded safely.
    """
    assert result.trace is not None
    entry = {
        "trace": native.dumps(result.trace).decode(),
        "diagnostics": result.diagnostics,
    }
    facts = result._java_facts
    if facts is not None:
        entry["java"] = {
            "status": facts.status,
            "reason": facts.reason,
            "phase": facts.phase,
            "diagnostics": facts.diagnostics,
            "label_quality": facts.label_quality,
            "context": facts.context._asdict(),
        }
    else:
        entry["modern"] = result._modern.decode() if result._modern else None
    payload = json.dumps(entry, ensure_ascii=False).encode()
    with (
        _locked(path.parent),
        tempfile.NamedTemporaryFile(
            dir=path.parent, delete_on_close=False
        ) as stage,
    ):
        stage.write(_checksum(path, payload) + b"\n")
        stage.write(payload)
        stage.close()
        os.replace(stage.name, path)


@dataclasses.dataclass
class Request:
    """One prepared execution, kept separate even for identical requests.

    Attributes:
        execute: Run the adapter on its prepared inputs.
        identity: Evidence required to accept a fresh result.
        path: Cache destination when inputs can be verified.
        notices: Storage diagnostics specific to this position.
        result: Retained hit or completed execution, absent until available.
    """

    execute: Callable[[], _jobs.TraceResult]
    identity: _jobs.CacheIdentity | None = None
    path: pathlib.Path | None = None
    notices: list[str] = dataclasses.field(default_factory=list)
    result: _jobs.TraceResult | None = None


def _prepare(
    job: _jobs.Job, tracer: _jobs.Tracer | None, root: pathlib.Path | None
) -> Request:
    """Binds one execution and its optional identity without cache access.

    Args:
        job: One validated program.
        tracer: Supplied adapter or None for the Java preview.
        root: Reserved storage directory, absent when caching is off.

    Returns:
        A separate execution for this input position.

    Raises:
        OSError: A source or installed artifact is unavailable.
        ValueError: The preview configuration or program is invalid.
    """
    notices = []
    if tracer is None:
        identity, execute = _preview.prepare(
            job, should_identify=root is not None
        )
    elif isinstance(tracer, _standalone.Adapter) and root is not None:
        identity, execute = _standalone.prepare(job, tracer.worker_heap_mib)
    else:
        execute = functools.partial(tracer, job)
        if root is None:
            return Request(execute)
        identify = getattr(tracer, "cache_identity", None)
        try:
            identity = identify(job) if callable(identify) else None
        except OSError as exc:
            notices.append(f"Cache identity unavailable: {exc}")
            identity = None

    if root is None:
        return Request(execute)
    if not isinstance(identity, _jobs.CacheIdentity) or not all(
        isinstance(component, str) and component.strip()
        for component in vars(identity).values()
    ):
        reason = (
            "preview source discovery cannot verify dependencies"
            if tracer is None and job.options.source_roots
            else "unknown build or unverified inputs"
        )
        notices.append(f"Cache bypassed: {reason}")
        return Request(execute, notices=notices)
    return Request(execute, identity, root / (_key(job, identity) + ".entry"))


def prepare(
    jobs: tuple[_jobs.Job, ...],
    tracer: _jobs.Tracer | None,
    mode: _jobs.CacheMode,
    directory: _jobs.PathInput | None,
) -> list[Request]:
    """Prepares every position before retaining any hits under one lock.

    Args:
        jobs: Validated independent programs in input order.
        tracer: Caller-owned adapter or None for the preview.
        mode: Execution and publication policy.
        directory: Caller-selected private directory for active modes.

    Returns:
        Ordered requests independent of subsequent cache changes.

    Raises:
        ValueError: Invalid settings or unsupported source selection.
        OSError: An input or installed executable is unavailable.
    """
    if mode != "off" and (mode not in ("reuse", "refresh") or not directory):
        raise ValueError("Use reuse or refresh with cache_dir (--cache-dir)")
    root = _root(directory) if mode != "off" and directory else None
    requests = [_prepare(job, tracer, root) for job in jobs]
    if mode != "reuse" or root is None or not any(r.path for r in requests):
        return requests
    try:
        with _locked(root):
            for request in requests:
                if request.path is None:
                    continue
                assert request.identity is not None
                try:
                    request.result = _read(request.path, request.identity)
                except (OSError, *_INVALID) as exc:
                    request.notices.append(f"Cache read failed: {exc}")
    except OSError as exc:
        for request in requests:
            if request.path is not None:
                request.notices.append(f"Cache read failed: {exc}")
    return requests


def finalize(requests: list[Request]) -> tuple[_jobs.TraceResult, ...]:
    """Publishes only the last eligible fresh execution for each key.

    Args:
        requests: Completed requests in input order.

    Returns:
        All outcomes in that order, with notices on the affected positions.
    """
    winners = {}
    for index, request in enumerate(requests):
        result = request.result
        assert result is not None
        if (
            request.path is not None
            and result.trace is not None
            and result.trace.cache_eligible
            and not result.cached
            and result.failure is None
        ):
            facts = result._java_facts
            if result.cache_identity == request.identity and (
                facts is None
                or _can_reuse_labels(facts.label_quality, result.diagnostics)
            ):
                winners[request.path] = index
            else:
                request.notices.append(
                    "Cache write skipped: unverified inputs or label quality"
                )

    results = []
    for index, request in enumerate(requests):
        result = request.result
        assert result is not None
        if request.path is not None and winners.get(request.path) == index:
            try:
                _write(request.path, result)
            except (OSError, ValueError, TypeError, RecursionError) as exc:
                request.notices.append(f"Cache write failed: {exc}")
        if request.notices:
            result = dataclasses.replace(
                result, diagnostics=(*result.diagnostics, *request.notices)
            )
        results.append(result)
    return tuple(results)


def _entries(root: pathlib.Path) -> Generator[tuple[pathlib.Path, int]]:
    """Finds regular entries directly under the locked directory.

    Args:
        root: Locked storage directory for this version.

    Yields:
        Entry paths and byte sizes, excluding links and staging files.

    Raises:
        OSError: Directory contents or metadata are inaccessible.
    """
    for path in sorted(root.iterdir()):
        if path.suffix == ".entry" and _KEY.fullmatch(path.stem):
            entry_stat = path.lstat()
            if stat.S_ISREG(entry_stat.st_mode):
                yield path, entry_stat.st_size


def inspect_cache(cache_dir: _jobs.PathInput) -> tuple[CacheEntry, ...]:
    """Lists entries by key and checks their integrity without running Java.

    Args:
        cache_dir: Private directory supplied to tracing or visualization.

    Returns:
        Metadata for each stored execution. Sum size_bytes for total usage.
        Valid entries still require matching inputs and builds for reuse.

    Raises:
        ValueError: No directory was specified.
        OSError: The directory cannot be locked or enumerated safely.
    """
    root = _root(cache_dir)
    entries = []
    with _locked(root):
        for path, size in _entries(root):
            try:
                _decode(path, path.read_bytes(), None)
            except OSError:
                status = "unreadable"
            except _INVALID:
                status = "invalid"
            else:
                status = "valid"
            entries.append(CacheEntry(path.stem, size, status))
    return tuple(entries)


def remove_cache_entry(cache_dir: _jobs.PathInput, key: str) -> bool:
    """Removes one stored execution under the shared cache lock.

    Args:
        cache_dir: Private directory supplied to tracing or visualization.
        key: Full key returned by inspect_cache.

    Returns:
        True if an entry was removed, False if absent.

    Raises:
        ValueError: The directory is empty or the key is malformed.
        OSError: The directory or entry could not be accessed safely.
    """
    if not _KEY.fullmatch(key):
        raise ValueError("Expected a full lowercase SHA-256 cache key")
    root = _root(cache_dir)
    with _locked(root):
        path = root / f"{key}.entry"
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                return False
        except FileNotFoundError:
            return False
        path.unlink()
        return True


def clear_cache(cache_dir: _jobs.PathInput) -> int:
    """Removes only stored executions, preserving other files and the lock.

    Args:
        cache_dir: Private directory supplied to tracing or visualization.

    Returns:
        Number of removed entries. Running guests can publish later.

    Raises:
        ValueError: No directory was specified.
        OSError: Access failed. Earlier removals remain in effect.
    """
    root = _root(cache_dir)
    with _locked(root):
        count = 0
        for path, _ in _entries(root):
            path.unlink()
            count += 1
        return count
