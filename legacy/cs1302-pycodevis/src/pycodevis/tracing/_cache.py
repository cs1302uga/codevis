"""Two-tier memory and SHA-256-verified disk cache for Java modern traces."""

import contextlib
import copy
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pycodevis import model
from pycodevis.tracing import _provision

_CACHE_SCHEMA_VERSION = 2


@dataclass(frozen=True)
class PruneResult:
    """Summary of a trace cache pruning run.

    Attributes:
        removed: Number of expired cache files removed (or eligible in
            ``dry_run`` mode).
        skipped: Number of entries skipped due to errors or active age.
        bytes_freed: Total bytes removed (or eligible in ``dry_run`` mode).
    """

    removed: int
    skipped: int
    bytes_freed: int


def build_trace_cache_key(
    *,
    source: str,
    toolchain: _provision.Toolchain,
    breakpoints: Sequence[model.BreakpointLike] | None,
    all_breakpoints: bool,
    accumulate_breakpoints: bool,
    class_path: Sequence[Path | str],
    stdin: str | None,
    stdin_file: Path | None,
    type_style: str,
    remove_main_args: bool,
    remove_method_this: bool,
    eval_enum_hash: bool,
    max_snapshots: int,
    inspection: str,
) -> str:
    """Build a unified SHA-256 cache key shared by one-shot and batch tracing.

    Hashes ``stdin_file`` contents so editing an input file in place
    invalidates cached traces, while keeping classpath entries literal per the
    v0.1.0 contract.

    Args:
        source: Java source text.
        toolchain: Active JDK and ``code-tracer.jar`` identity.
        breakpoints: Optional requested line numbers.
        all_breakpoints: Whether all executable breakpoints are captured.
        accumulate_breakpoints: Whether repeated breakpoint hits accumulate.
        class_path: Literal classpath entries passed to the tracer.
        stdin: Optional inline guest standard input string.
        stdin_file: Optional path to a file supplied as guest standard input.
        type_style: Tracer type formatting mode (``"simple"`` or ``"fqn"``).
        remove_main_args: Whether ``main(String[] args)`` is omitted.
        remove_method_this: Whether ``this`` receiver metadata is omitted.
        eval_enum_hash: Whether lazy enum hash codes are evaluated.
        max_snapshots: Maximum captured snapshot budget.
        inspection: Inspection mode (``"TRUSTED"`` or ``"FIELDS"``).

    Returns:
        64-character lowercase hexadecimal SHA-256 cache key.
    """
    stdin_file_sha: str | None = None
    if stdin_file is not None:
        stdin_file_sha = _provision.sha256_file(stdin_file)

    payload = {
        "schema": _CACHE_SCHEMA_VERSION,
        "format": "modern",
        "source": source,
        "jdk_home": str(toolchain.jdk_home),
        "jdk_version": toolchain.jdk_version,
        "tracer_commit": toolchain.tracer_commit,
        "tracer_jar_sha256": toolchain.tracer_jar_sha256,
        "breakpoints": (
            list(model.normalize_breakpoints(breakpoints))
            if breakpoints is not None
            else None
        ),
        "all_breakpoints": bool(all_breakpoints),
        "accumulate_breakpoints": bool(accumulate_breakpoints),
        "class_path": [str(entry) for entry in class_path],
        "stdin": stdin or None,
        "stdin_file_sha256": stdin_file_sha,
        "type_style": type_style,
        "remove_main_args": bool(remove_main_args),
        "remove_method_this": bool(remove_method_this),
        "eval_enum_hash": bool(eval_enum_hash),
        "max_snapshots": int(max_snapshots),
        "inspection": inspection,
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def prune_trace_cache(
    cache_dir: Path,
    *,
    max_age_days: int = 30,
    dry_run: bool = False,
) -> PruneResult:
    """Remove disk trace cache files older than ``max_age_days``.

    Args:
        cache_dir: Directory containing ``*.json`` cache records.
        max_age_days: Age threshold in days based on file mtime (touched on
            cache hits).
        dry_run: When ``True``, count eligible entries without deleting files.

    Returns:
        ``PruneResult`` summarizing removed/eligible files and freed bytes.
    """
    if not cache_dir.is_dir():
        return PruneResult(removed=0, skipped=0, bytes_freed=0)

    cutoff = time.time() - (max_age_days * 86400.0)
    removed = 0
    skipped = 0
    bytes_freed = 0

    for entry in cache_dir.iterdir():
        if entry.suffix != ".json" or not entry.is_file():
            continue
        try:
            st = entry.stat()
        except OSError:
            skipped += 1
            continue
        if st.st_mtime >= cutoff:
            skipped += 1
            continue
        if dry_run:
            removed += 1
            bytes_freed += st.st_size
            continue
        try:
            entry.unlink()
            removed += 1
            bytes_freed += st.st_size
        except OSError:
            skipped += 1

    return PruneResult(
        removed=removed,
        skipped=skipped,
        bytes_freed=bytes_freed,
    )


class TraceCache:
    """Thread-safe memory and SHA-256-verified disk cache for trace dicts.

    Uses per-key lock coalescing so concurrent callers requesting the same
    uncached trace execute the tracer only once.

    Attributes:
        cache_dir: Optional directory for persistent JSON cache records.
        memory: Whether in-process memory caching is enabled.
    """

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        memory: bool = True,
    ) -> None:
        """Initialize the trace cache.

        Args:
            cache_dir: Directory for persistent disk cache entries, or
                ``None`` for memory-only caching.
            memory: Whether to keep deserialized entries in memory.
        """
        self.cache_dir: Path | None = cache_dir
        self.memory: bool = memory
        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)
        self._meta_lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._mem: dict[str, dict[str, Any]] = {}

    def _lock_for(self, key: str) -> threading.Lock:
        """Return or create the per-key coalescing lock."""
        with self._meta_lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def _disk_path(self, key: str) -> Path | None:
        """Return the persistent JSON path for ``key`` when disk cache is on."""
        if self.cache_dir is None:
            return None
        return self.cache_dir / f"{key}.json"

    def _read_disk(self, key: str) -> dict[str, Any] | None:
        """Load and SHA-256-verify a disk cache record, ignoring corruption.

        Args:
            key: 64-character hex cache key.

        Returns:
            Deserialized trace dictionary, or ``None`` if absent or corrupt.
        """
        path = self._disk_path(key)
        if path is None or not path.is_file():
            return None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if (
                not isinstance(record, dict)
                or record.get("schema") != _CACHE_SCHEMA_VERSION
                or record.get("key") != key
            ):
                return None
            trace_obj = record.get("trace")
            expected_sha = record.get("sha256")
            if not isinstance(trace_obj, dict) or not isinstance(
                expected_sha, str
            ):
                return None
            canonical = json.dumps(
                trace_obj,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            if hashlib.sha256(canonical).hexdigest() != expected_sha:
                path.unlink(missing_ok=True)
                return None
            with contextlib.suppress(OSError):
                os.utime(path, None)
            return trace_obj
        except OSError, ValueError:
            path.unlink(missing_ok=True)
            return None

    def _write_disk(self, key: str, trace_obj: dict[str, Any]) -> None:
        """Atomically persist a SHA-256-tagged trace record to disk."""
        path = self._disk_path(key)
        if path is None:
            return
        canonical = json.dumps(
            trace_obj,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        record = {
            "schema": _CACHE_SCHEMA_VERSION,
            "key": key,
            "sha256": hashlib.sha256(canonical).hexdigest(),
            "trace": trace_obj,
        }
        tmp_path = (
            path.parent
            / f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
        )
        try:
            tmp_path.write_text(json.dumps(record), encoding="utf-8")
            os.replace(tmp_path, path)
        except OSError:
            tmp_path.unlink(missing_ok=True)

    def get(self, key: str) -> dict[str, Any] | None:
        """Look up ``key`` in memory and then on disk.

        Args:
            key: 64-character hex cache key.

        Returns:
            Deep copy of the cached trace dictionary, or ``None`` on a miss.
        """
        if self.memory:
            with self._meta_lock:
                hit = self._mem.get(key)
            if hit is not None:
                return copy.deepcopy(hit)

        disk_hit = self._read_disk(key)
        if disk_hit is not None:
            if self.memory:
                with self._meta_lock:
                    self._mem[key] = copy.deepcopy(disk_hit)
            return disk_hit
        return None

    def put(self, key: str, trace_obj: dict[str, Any]) -> None:
        """Store ``trace_obj`` in memory and/or disk cache.

        Args:
            key: 64-character hex cache key.
            trace_obj: Modern trace JSON dictionary to store.
        """
        snapshot = copy.deepcopy(trace_obj)
        if self.memory:
            with self._meta_lock:
                self._mem[key] = snapshot
        self._write_disk(key, snapshot)

    def get_or_compute(
        self,
        key: str,
        compute: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        """Return cached trace for ``key`` or compute once under a key lock.

        Args:
            key: 64-character hex cache key.
            compute: Zero-argument callable invoked on cache miss.

        Returns:
            Deep copy of the cached or newly computed trace dictionary.
        """
        existing = self.get(key)
        if existing is not None:
            return existing

        with self._lock_for(key):
            existing = self.get(key)
            if existing is not None:
                return existing
            result = compute()
            self.put(key, result)
            return copy.deepcopy(result)

    def prune(
        self,
        *,
        max_age_days: int = 30,
        dry_run: bool = False,
    ) -> PruneResult:
        """Prune expired disk cache entries.

        Args:
            max_age_days: Age threshold in days.
            dry_run: When ``True``, report eligible entries without deleting.

        Returns:
            ``PruneResult`` summarizing pruned entries.
        """
        if self.cache_dir is None:
            return PruneResult(removed=0, skipped=0, bytes_freed=0)
        return prune_trace_cache(
            self.cache_dir,
            max_age_days=max_age_days,
            dry_run=dry_run,
        )
