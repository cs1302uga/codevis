"""Java tracing, toolchain provisioning, batch execution, and caching.

Exposes a small interface over JDK 21+ discovery/Adoptium installation,
pinned ``cs1302-tracer`` (``main`` commit ``91c34ec``) building, one-shot
tracing, persistent ``batch-trace`` worker pools, and SHA-256 disk caching.
"""

from pycodevis.tracing._batch import BatchTraceJob, BatchTracerClient
from pycodevis.tracing._cache import (
    PruneResult,
    TraceCache,
    build_trace_cache_key,
    prune_trace_cache,
)
from pycodevis.tracing._env import jdk_executable, sanitize_java_env
from pycodevis.tracing._provision import (
    Toolchain,
    TracerPin,
    canonical_tree_sha256,
    default_cache_dir,
    discover_or_install_jdk,
    ensure_toolchain,
    extract_archive_safely,
    load_tracer_pin,
    sha256_file,
    validate_jdk_home,
)
from pycodevis.tracing._runner import (
    BreakpointInfo,
    list_breakpoints,
    trace_java_raw,
    validate_timeout_secs,
)
from pycodevis.tracing._sources import (
    JavaSource,
    coerce_java_source,
    make_source_bundle,
)

__all__ = [
    "BatchTraceJob",
    "BatchTracerClient",
    "BreakpointInfo",
    "JavaSource",
    "PruneResult",
    "Toolchain",
    "TraceCache",
    "TracerPin",
    "build_trace_cache_key",
    "canonical_tree_sha256",
    "coerce_java_source",
    "default_cache_dir",
    "discover_or_install_jdk",
    "ensure_toolchain",
    "extract_archive_safely",
    "jdk_executable",
    "list_breakpoints",
    "load_tracer_pin",
    "make_source_bundle",
    "prune_trace_cache",
    "sanitize_java_env",
    "sha256_file",
    "trace_java_raw",
    "validate_jdk_home",
    "validate_timeout_secs",
]
