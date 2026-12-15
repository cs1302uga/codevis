"""Match and publish complete executions in a caller's private directory."""

import contextlib
import dataclasses
import functools
import hashlib
import json
import os
import pathlib
import tempfile
from collections.abc import Generator

from codevis_core import native

from codevis import _jobs, _preview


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
        "options": vars(job.options),
    }
    data = json.dumps(settings, default=str, sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()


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
    info = directory.lstat()
    if directory.is_symlink() or (
        os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
    ):
        raise OSError("Expected a private cache directory")
    with (directory / "lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _read(
    path: pathlib.Path, identity: _jobs.CacheIdentity
) -> _jobs.TraceResult | None:
    """Retains a validated entry independently of later file changes.

    Args:
        path: Entry named by the execution key.
        identity: Current matching producer, adapter and inputs.

    Returns:
        The original observations and notices, or None for an absent entry.

    Raises:
        OSError: Storage cannot be read.
        ValueError: An entry is damaged, misplaced or ineligible.
    """
    with _locked(path.parent):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
    checksum, _, payload = data.partition(b"\n")
    if checksum != _checksum(path, payload):
        raise ValueError("Cache checksum mismatch")
    entry = json.loads(payload)
    trace = native.loads(entry["trace"])
    notices = entry["diagnostics"]
    modern = entry["modern"]
    if (
        not trace.cache_eligible
        or not isinstance(notices, list)
        or not all(isinstance(n, str) for n in notices)
        or not isinstance(modern, str | None)
    ):
        raise ValueError("Invalid cache entry")
    return _jobs.TraceResult(
        trace,
        tuple(notices),
        cached=True,
        cache_identity=identity,
        _modern=modern.encode() if modern is not None else None,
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
    payload = json.dumps(
        {
            "trace": native.dumps(result.trace).decode(),
            "diagnostics": result.diagnostics,
            "modern": result._modern.decode() if result._modern else None,
        },
        ensure_ascii=False,
    ).encode()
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


def run(
    job: _jobs.Job,
    tracer: _jobs.Tracer | None,
    mode: _jobs.CacheMode,
    directory: _jobs.PathInput | None,
) -> _jobs.TraceResult:
    """Selects an eligible hit or runs one job and verifies publication.

    Args:
        job: Prepared request with effective settings.
        tracer: Supplied adapter or None for the preview.
        mode: Explicit reuse or refresh.
        directory: Caller-selected parent directory.

    Returns:
        A retained hit or fresh result including any storage notices.

    Raises:
        ValueError: A mode, directory or request is invalid.
        OSError: An execution input is unavailable.
        KeyboardInterrupt: Interrupted during the request.
    """
    if mode not in ("reuse", "refresh") or not directory:
        raise ValueError("Use reuse or refresh with cache_dir (--cache-dir)")
    root = pathlib.Path(directory).absolute() / "codevis-v1"
    notices = []
    if tracer is None:
        identity, execute = _preview.prepare(job)
    else:
        identify = getattr(tracer, "cache_identity", None)
        try:
            identity = identify(job) if callable(identify) else None
        except OSError as exc:
            notices.append(f"Cache identity unavailable: {exc}")
            identity = None

        execute = functools.partial(tracer, job)

    if not isinstance(identity, _jobs.CacheIdentity) or not all(
        isinstance(value, str) and value.strip()
        for value in vars(identity).values()
    ):
        reason = (
            "preview source discovery cannot verify dependencies"
            if tracer is None and job.options.source_roots
            else "unknown build or unverified inputs"
        )
        notices.append(f"Cache bypassed: {reason}")
        path = None
    else:
        path = root / (_key(job, identity) + ".entry")
        if mode == "reuse":
            try:
                hit = _read(path, identity)
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                RecursionError,
            ) as exc:
                notices.append(f"Cache read failed: {exc}")
            else:
                if hit is not None:
                    return hit

    result = execute()
    if (
        path is not None
        and result.trace is not None
        and result.trace.cache_eligible
        and not result.cached
        and result.failure is None
    ):
        if result.cache_identity != identity:
            notices.append(
                "Cache write skipped: unverified inputs or label quality"
            )
        else:
            try:
                _write(path, result)
            except (OSError, ValueError, TypeError, RecursionError) as exc:
                notices.append(f"Cache write failed: {exc}")
    return dataclasses.replace(
        result, diagnostics=(*result.diagnostics, *notices)
    )
