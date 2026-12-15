"""Translate one trusted Codevis job to the external preview JAR and back."""

import dataclasses
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
from typing import Any, Literal

import codevis_core as core

from codevis import _jobs

# The CLI and the result envelope use different spellings for the same limits.
LIMITS = {
    "timeout_ms": "timeoutMillis",
    "max_snapshots": "snapshots",
    "max_output_bytes": "outputBytes",
    "max_heap_objects": "heapObjects",
    "max_elements": "elements",
    "max_trace_bytes": "traceBytes",
    "max_source_bytes": "sourceBytes",
    "max_source_files": "sourceFiles",
    "max_snapshot_bytes": "snapshotBytes",
    "max_frames": "frames",
    "max_threads": "threads",
}
_PACKAGE = re.compile(r"\bpackage\s+([\w.]+)\s*;")
_LITERAL = re.compile(
    r'//[^\n\r]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
    re.DOTALL,
)


def neighbor_roots(files: tuple[pathlib.Path, ...]) -> tuple[pathlib.Path, ...]:
    """Infers CLI roots from matching package suffixes or source parents.

    Args:
        files: Explicit source paths in command order.

    Returns:
        Unique roots in first-seen order.

    Raises:
        OSError: An input is unreadable.
    """
    roots = {}
    for file in files:
        parent = file.resolve(strict=True).parent
        code = _LITERAL.sub(" ", file.read_text(encoding="utf-8"))
        package = _PACKAGE.search(code)
        if package:
            parts = package[1].split(".")
            if parent.parts[-len(parts) :] == tuple(parts):
                parent = parent.parents[len(parts) - 1]
        roots[parent] = None
    return tuple(roots)


def _source(job: _jobs.Job) -> str:
    """Streams text or bundles files so Python never infers source roots.

    Args:
        job: Explicit text or the files to compile together.

    Returns:
        One UTF-8 source payload for the engine's stdin.

    Raises:
        OSError: A source could not be read.
        ValueError: Unsafe bundle names or ambiguous entry selection.
    """
    if job.text is not None:
        return job.text
    files = {}
    for path in job.files:
        text = path.read_bytes().decode("utf-8")
        code = _LITERAL.sub(" ", text)
        package = _PACKAGE.search(code)
        prefix = package[1].replace(".", "/") + "/" if package else ""
        name = prefix + path.name
        if (
            not re.fullmatch(r"[\w$]+(?:/[\w$]+)*\.java", name)
            or name in files
            or re.search(
                r"^//[ \t]*[=-]{3,}.*\.java[ \t]*[=-]{3,}", text, re.MULTILINE
            )
        ):
            raise ValueError(f"Unsupported or duplicate preview source: {path}")
        files[name] = text
    order = list(files)
    if job.main_class is not None:
        entry = job.main_class.replace(".", "/") + ".java"
        if entry not in files:
            raise ValueError("Entry class must match a named Java source")
        # The engine tries other files if the first has no main. Only offer
        # explicit selection for a conventional, unambiguous declaration.
        code = _LITERAL.sub(" ", files[entry])
        classes = re.findall(
            r"\b(?:class|record|enum|interface)\s+([\w$]+)", code
        )
        if classes != [pathlib.Path(entry).stem] or not re.search(
            r"\bpublic\s+static\s+void\s+main\s*\(\s*(?:java\.lang\.)?"
            r"String\s*(?:\[\s*\]|\.\.\.)\s*[\w$]+\s*\)",
            code,
        ):
            raise ValueError(
                "Select one class with public static void main(String[] args)"
            )
        order.remove(entry)
        order.insert(0, entry)
    return "\n".join(f"// --- {name} ---\n{files[name]}" for name in order)


def _stream(
    observed: core.OutputStream, final: str, truncated: bool
) -> core.OutputStream:
    """Retains post-snapshot bytes without advancing any step's boundary.

    Args:
        observed: Output already committed at steps.
        final: Cumulative stream at termination.
        truncated: Whether the engine stopped at this stream's limit.

    Returns:
        The retained stream with any suffix in a separate chunk.

    Raises:
        ValueError: The envelope contradicts an earlier observation.
    """
    prefix = "".join(observed.chunks)
    if not final.startswith(prefix):
        raise ValueError("Inconsistent preview output")
    suffix = final[len(prefix) :]
    return core.OutputStream(
        observed.chunks + ((suffix,) if suffix else ()), truncated
    )


def _adapt(
    result: dict[str, Any], job: _jobs.Job, digest: str, notice: str
) -> _jobs.TraceResult:
    """Validates the preview envelope and distinguishes stop from guest exit.

    Args:
        result: Parsed single-run engine envelope.
        job: Request with effective roots and budgets.
        digest: SHA-256 of the engine before launching the request.
        notice: JVM startup line introduced by the heap option.

    Returns:
        A validated result including compiler diagnostics or partial state.

    Raises:
        ValueError: An envelope or its observations cannot be trusted.
        KeyError: A required field is absent.
        TypeError: A field has the wrong type.
    """
    if (
        result["schemaVersion"] != 1
        or result["format"] != "modern"
        or result["status"] not in ("stopped", "failed", "completed")
        or type(result["complete"]) is not bool
        or not isinstance(result["stdout"], str)
        or not isinstance(result["stderr"], str)
        or not isinstance(result["stopReason"], str | None)
    ):
        raise ValueError("Unsupported preview envelope")
    limits = result["limits"]
    if any(
        limits[name] != getattr(job.options, key)
        for key, name in LIMITS.items()
    ):
        raise ValueError("Engine did not honor the requested limits")
    diagnostics = result["diagnostics"]
    if not isinstance(diagnostics, list) or not all(
        isinstance(d, str) for d in diagnostics
    ):
        raise ValueError("Invalid preview diagnostics")
    reason = result["stopReason"]
    if not reason and (
        result["status"] != "completed" or not result["complete"]
    ):
        reason = "tracer_failure"
    if result["trace"] is None:
        return _jobs.TraceResult(
            None, tuple(diagnostics), reason or "missing_trace"
        )
    modern = json.dumps(result["trace"], allow_nan=False).encode()
    raw = core.loads(modern, format="modern")
    outcome = core.GuestOutcome()
    stop: Literal["deadline", "limit", "tracer_failure"] | None = None
    if not reason:
        outcome = core.GuestOutcome("success")
    elif reason == "guest_exception":
        outcome = core.GuestOutcome(
            "uncaught_exception", diagnostics[0] if diagnostics else None
        )
    elif reason == "timeout":
        stop = "deadline"
    elif reason.endswith("_limit"):
        stop = "limit"
    else:
        stop = "tracer_failure"
    capped = reason == "output_limit"
    counts = result["counters"]
    budget = job.options.max_output_bytes
    err = result["stderr"]
    notice = notice.rstrip("\n") + (
        "\r\n" if err.startswith(notice.rstrip("\n") + "\r\n") else "\n"
    )
    if capped and notice.startswith(err):
        err = ""
    else:
        err = err.removeprefix(notice)
    provenance = dict(
        raw.provenance,
        engine="preview",
        engine_sha256=digest,
        files=json.dumps([str(p.resolve()) for p in job.files]),
        source_roots=json.dumps(
            [str(pathlib.Path(p).resolve()) for p in job.options.source_roots]
        ),
        limits=json.dumps(
            dict(limits, heapMiB=job.options.heap_mib), sort_keys=True
        ),
    )
    trace = dataclasses.replace(
        raw,
        completeness="complete" if result["complete"] else "incomplete",
        guest_outcome=outcome,
        stop_reason=stop,
        provenance=provenance,
        stdout=_stream(
            raw.stdout,
            result["stdout"],
            capped and counts["stdoutBytes"] >= budget,
        ),
        stderr=_stream(
            raw.stderr, err, capped and counts["stderrBytes"] >= budget
        ),
    )
    return _jobs.TraceResult(trace, tuple(diagnostics), reason, _modern=modern)


def run(job: _jobs.Job) -> _jobs.TraceResult:
    """Starts one external engine for one trusted program.

    Args:
        job: Explicit execution settings and inputs.

    Returns:
        Engine diagnostics and any usable trace, without retrying the guest.

    Raises:
        OSError: A file or JDK executable cannot be accessed.
        ValueError: The engine or the source request is misconfigured.
        KeyboardInterrupt: The caller interrupted execution.
    """
    source = _source(job)
    options = job.options
    roots = []
    for root in options.source_roots:
        path = pathlib.Path(root).resolve(strict=True)
        if not path.is_dir() or os.pathsep in str(path):
            raise ValueError(f"Invalid source root: {path}")
        roots.append(f"--source-path={path}")
    jar = pathlib.Path(os.environ.get("CODEVIS_PREVIEW_JAR", ""))
    if not jar.is_file():
        raise ValueError("Set CODEVIS_PREVIEW_JAR to the external preview JAR")
    with jar.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    home = os.environ.get("JAVA_HOME")
    search = str(pathlib.Path(home) / "bin") if home else None
    java = shutil.which("java", path=search)
    if not java or not shutil.which("javac", path=search):
        raise ValueError("Configure a JDK with java and javac")
    env = os.environ.copy()
    for key in ("CLASSPATH", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS"):
        env.pop(key, None)
    env["JAVA_TOOL_OPTIONS"] = f"-Xmx{options.heap_mib}m"
    notice = f"Picked up JAVA_TOOL_OPTIONS: {env['JAVA_TOOL_OPTIONS']}\n"
    budgets = [
        f"--{key.replace('_', '-')}={getattr(options, key)}" for key in LIMITS
    ]
    with tempfile.TemporaryDirectory() as tmp:
        stdin = pathlib.Path(tmp) / "stdin"
        stdin.write_bytes(job.stdin.encode())
        command = [
            java,
            "-jar",
            str(jar.resolve()),
            "trace",
            "--result-envelope",
            "--format=modern",
            "--all-breakpoints",
            "--accumulate-breakpoints",
            "--remove-main-args",
            "--type-style=simple",
            *budgets,
            *roots,
            f"--stdin-file={stdin}",
            "--",
            *job.args,
        ]
        try:
            proc = subprocess.run(
                command,
                check=False,
                input=source.encode(),
                capture_output=True,
                env=env,
                timeout=options.timeout_ms / 1000 + 15,
            )
        except subprocess.TimeoutExpired:
            return _jobs.TraceResult(
                None, ("Preview engine timed out",), "timeout"
            )
    if not proc.stdout:
        message = proc.stderr.decode(errors="replace").removeprefix(notice)
        raise ValueError(message.strip() or "Preview engine failed to start")
    try:
        result = _adapt(json.loads(proc.stdout), job, digest, notice)
    except (ValueError, KeyError, TypeError) as exc:
        return _jobs.TraceResult(
            None, (f"Invalid preview response: {exc}",), "tracer_failure"
        )
    if proc.returncode and not result.failure and result.trace is not None:
        interrupted = dataclasses.replace(
            result.trace,
            completeness="incomplete",
            stop_reason="tracer_failure",
            guest_outcome=core.GuestOutcome(),
        )
        return dataclasses.replace(
            result, trace=interrupted, failure="tracer_failure"
        )
    return result
