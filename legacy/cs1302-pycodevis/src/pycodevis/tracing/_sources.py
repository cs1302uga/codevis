"""Source-bundle encoding and multi-file Java input coercion.

Normalizes ``str``, ``Path``, ``Mapping[str, str]``, and ``Sequence[Path]``
inputs into a single ``str`` source payload suitable for ``code-tracer.jar``'s
universal ``// ---<path> ---`` source bundle transport.
"""

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from pycodevis import errors

type JavaSource = str | Path | Mapping[str, str] | Sequence[Path]

_LINE_SPLIT_RE = re.compile(r"[\n\r\u0085\u2028\u2029]")


def _extract_delimiter_path(line: str) -> str | None:
    """Return bundle path if ``line`` matches ``cs1302-tracer`` delimiters.

    Exact port of ``SourceDelimiters.path(String)``: column-0 ``//``,
    optional spaces/tabs, at least 3 marker characters (``-`` or ``=``,
    including mixed runs), non-empty ``.java`` path candidate, and at least
    3 trailing marker characters.
    """
    if not line.startswith("//"):
        return None
    i = 2
    n = len(line)
    while i < n and line[i] in " \t":
        i += 1
    start_markers = i
    while i < n and line[i] in "-=":
        i += 1
    if i - start_markers < 3:
        return None

    end = n
    while end > i and line[end - 1] in " \t":
        end -= 1
    end_markers = end
    while end > i and line[end - 1] in "-=":
        end -= 1
    if end_markers - end < 3:
        return None

    candidate = line[i:end].strip(" \t")
    if not candidate or not candidate.endswith(".java"):
        return None
    return candidate


def _validate_bundle_path(raw_key: str) -> str:
    """Validate and return a safe relative POSIX ``.java`` bundle path.

    Args:
        raw_key: Logical source path key (e.g. ``"Main.java"`` or
            ``"pkg/Helper.java"``).

    Returns:
        Validated relative POSIX ``.java`` path.

    Raises:
        ValidationError: If ``raw_key`` is not a safe relative ``.java`` path.
    """
    if not isinstance(raw_key, str) or not raw_key:
        raise errors.ValidationError(
            "Source bundle keys must be non-empty strings."
        )
    if raw_key != raw_key.strip():
        raise errors.ValidationError(
            f"Source bundle key {raw_key!r} must not have leading or trailing "
            "whitespace."
        )
    if "\\" in raw_key or ":" in raw_key:
        raise errors.ValidationError(
            f"Source bundle key {raw_key!r} must be a relative POSIX path "
            "without backslashes or colons."
        )
    if any(
        ord(ch) < 32 or ord(ch) == 127 or ch in "\u0085\u2028\u2029"
        for ch in raw_key
    ):
        raise errors.ValidationError(
            f"Source bundle key {raw_key!r} contains disallowed control or "
            "line-break characters."
        )
    if raw_key[0] in "-=":
        raise errors.ValidationError(
            f"Source bundle key {raw_key!r} must not start with '-' or '='."
        )
    if raw_key.startswith("/") or "//" in raw_key:
        raise errors.ValidationError(
            f"Source bundle key {raw_key!r} must be a clean relative POSIX "
            "path."
        )
    segments = raw_key.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise errors.ValidationError(
            f"Source bundle key {raw_key!r} contains disallowed path segments."
        )
    if not raw_key.endswith(".java") or segments[-1] == ".java":
        raise errors.ValidationError(
            f"Source bundle key {raw_key!r} must end with a non-empty "
            "'.java' filename."
        )
    return raw_key


def _contains_delimiter_line(content: str) -> bool:
    """Return whether ``content`` contains a tracer bundle-delimiter line."""
    return any(
        _extract_delimiter_path(line) is not None
        for line in _LINE_SPLIT_RE.split(content)
    )


def make_source_bundle(sources: Mapping[str, str]) -> str:
    """Encode a mapping of relative ``.java`` paths to source text as a bundle.

    Produces a deterministic ``// ---<path> ---`` bundle accepted universally
    by ``code-tracer.jar`` across one-shot ``trace``, ``batch-trace``,
    ``list-breakpoints``, and ``--inspection FIELDS``. Keys are sorted
    lexicographically so identical source sets always yield the same cache key.

    Args:
        sources: Non-empty mapping of relative POSIX ``.java`` paths to UTF-8
            Java source strings.

    Returns:
        Encoded source bundle string.

    Raises:
        ValidationError: If ``sources`` is empty, contains invalid keys,
            non-string values, or content lines matching the tracer's bundle
            delimiter grammar.
    """
    if not isinstance(sources, Mapping) or not sources:
        raise errors.ValidationError(
            "Source mapping must be a non-empty Mapping[str, str]."
        )

    validated: dict[str, str] = {}
    for raw_key, content in sources.items():
        key = _validate_bundle_path(raw_key)
        if key in validated:
            raise errors.ValidationError(
                f"Duplicate source bundle key {key!r}."
            )
        if not isinstance(content, str):
            raise errors.ValidationError(
                f"Source content for {key!r} must be str; got "
                f"{type(content).__name__}."
            )
        if _contains_delimiter_line(content):
            raise errors.ValidationError(
                f"Source content for {key!r} contains a line matching the "
                "tracer bundle delimiter syntax ('// ---...java---')."
            )
        validated[key] = content

    parts: list[str] = []
    for key in sorted(validated):
        body = validated[key]
        if body and not body.endswith("\n"):
            body = body + "\n"
        parts.append(f"// ---{key} ---\n{body}")
    return "".join(parts)


def _read_path_utf8(path: Path) -> str:
    """Read a single ``.java`` file as UTF-8.

    Returns:
        UTF-8 source text.

    Raises:
        ValidationError: If ``path`` does not exist or cannot be read.
    """
    if not path.is_file():
        raise errors.ValidationError(f"Java source file does not exist: {path}")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise errors.ValidationError(
            f"Failed to read Java source file {path}: {exc}"
        ) from exc


def coerce_java_source(source: JavaSource) -> str:
    """Coerce single- or multi-file Java inputs into one tracer source string.

    - ``str``: returned verbatim (supports single files and pre-encoded
      bundles).
    - ``Path``: reads only that single file (isolated; no neighbor discovery).
    - ``Mapping[str, str]``: encoded via ``make_source_bundle``.
    - ``Sequence[Path]``: single unique file reads verbatim; multiple files
      are encoded as a deterministic bundle keyed by relative POSIX paths from
      their common ancestor directory.

    Args:
        source: Inline source string, single ``Path``, filename-to-source
            ``Mapping``, or non-empty ``Sequence[Path]``.

    Returns:
        UTF-8 Java source string or encoded source bundle.

    Raises:
        ValidationError: If ``source`` has an unsupported type, is empty,
            references missing files, or has colliding bundle keys.
    """
    if isinstance(source, str):
        return source
    if isinstance(source, Path):
        return _read_path_utf8(source)
    if isinstance(source, Mapping):
        return make_source_bundle(source)
    if isinstance(source, Sequence) and not isinstance(
        source, (bytes, bytearray)
    ):
        if not source:
            raise errors.ValidationError(
                "Java source path sequence must be non-empty."
            )
        paths: list[Path] = []
        seen_resolved: set[Path] = set()
        for item in source:
            if not isinstance(item, Path):
                raise errors.ValidationError(
                    "Multi-file Java source sequence must contain Path "
                    f"objects; got {type(item).__name__}."
                )
            resolved = item.resolve()
            if resolved in seen_resolved:
                continue
            seen_resolved.add(resolved)
            paths.append(item)

        if len(paths) == 1:
            return _read_path_utf8(paths[0])

        resolved_paths = [p.resolve() for p in paths]
        try:
            common_root = Path(
                os.path.commonpath([str(p.parent) for p in resolved_paths])
            )
        except ValueError:
            common_root = None

        mapping: dict[str, str] = {}
        for orig_path, res_path in zip(paths, resolved_paths, strict=True):
            rel_key = (
                res_path.relative_to(common_root).as_posix()
                if common_root is not None
                else res_path.name
            )
            if rel_key in mapping:
                raise errors.ValidationError(
                    f"Multiple input files resolve to the same bundle path "
                    f"{rel_key!r}."
                )
            mapping[rel_key] = _read_path_utf8(orig_path)
        return make_source_bundle(mapping)

    raise errors.ValidationError(
        "Java source must be str, Path, Mapping[str, str], or Sequence[Path]; "
        f"got {type(source).__name__}."
    )
