"""Prepare submitted sources and read executable locations from javac output."""

import os
import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from ._model import Job, Location, StopError

_MARK = re.compile(
    r"(?:\A|(?<=[\r\n\x85\u2028\u2029]))//[ \t]*[-=]{3,}[ \t]*"
    r"([^\r\n\x85\u2028\u2029]+?\.java)[ \t]*[-=]{3,}[ \t]*"
    r"(?:\r\n|[\r\n\x85\u2028\u2029]|\Z)"
)
_SKIP = re.compile(
    r'//[^\r\n]*|/\*.*?\*/|"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\])*"|'
    r"'(?:\\.|[^'\\])*'",
    re.DOTALL,
)
_DECL = re.compile(
    r"\bpublic\s+(?:(?:abstract|final|sealed|non-sealed|strictfp)\s+)*"
    r"(?:class|interface|enum|record)\s+([\w$]+)|[{}]"
)
_MAIN = {"([Ljava/lang/String;)V", "()V"}


@dataclass
class Submission:
    """Source bytes fixed for one submission.

    Attributes:
        job: Original request.
        options: Resolved job settings.
        code: Original or combined text.
        files: Submission paths and text.
        sources: Text indexed by package-relative debug path.
    """

    job: Job
    options: dict[str, Any]
    code: str
    files: dict[str, str]
    sources: dict[str, str]


def _public(text: str) -> str:
    """Selects a top-level public type for an unnamed source.

    Args:
        text: Source with comments and literals removed.

    Returns:
        The filename for the type.

    Raises:
        StopError: The public type is ambiguous or absent.
    """
    depth = 0
    names = []
    for m in _DECL.finditer(text):
        if m[1]:
            if not depth:
                names.append(m[1])
        else:
            depth += 1 if m[0] == "{" else -1
    if len(names) != 1:
        raise StopError("compile_error", "Expected one public top-level type")
    return names[0] + ".java"


def prepare(job: Job, options: dict[str, Any]) -> Submission:
    """Reads inputs and normalizes source paths before creating a workspace.

    Args:
        job: One validated request.
        options: Fresh settings for this submission.

    Returns:
        Source text in submission order.

    Raises:
        OSError: A requested file could not be read.
        StopError: A source limit or content error prevents compilation.
    """
    for key in ("source_roots", "class_path"):
        options[key] = tuple(Path(p).resolve() for p in options[key])
    cap = options["max_source_bytes"]
    items = []
    size = 0
    if job.source is not None:
        items.append(("", job.source))
        size = len(job.source.encode())
    else:
        for path in job.paths:
            with Path(path).open("rb") as f:
                data = f.read() if cap is None else f.read(cap - size + 1)
            size += len(data)
            if cap and size > cap:
                raise StopError("source_limit")
            items.append((Path(path).name, data.decode("utf-8")))
    if cap and size > cap:
        raise StopError("source_limit")
    code = items[0][1]
    if len(items) == 1:
        markers = list(_MARK.finditer(code))
        if markers:
            items = [
                (
                    m[1],
                    code[
                        m.end() : markers[i + 1].start()
                        if i + 1 < len(markers)
                        else len(code)
                    ],
                )
                for i, m in enumerate(markers)
            ]
    else:
        code = "".join(f"// --- {name} ---\n{body}" for name, body in items)
    if options["max_source_files"] and len(items) > options["max_source_files"]:
        raise StopError("source_file_limit")
    files = {}
    sources = {}
    for name, body in items:
        # Translate Unicode escapes for identifying source names only.
        decoded = re.sub(
            r"\\\\|\\u+([0-9A-Fa-f]{4})",
            lambda m: chr(int(m[1], 16)) if m[1] else m[0],
            body,
        )
        text = _SKIP.sub(" ", decoded)
        pkg = re.search(r"\bpackage\s+([\w$]+(?:\s*\.\s*[\w$]+)*)\s*;", text)
        prefix = "".join(pkg[1].split()).replace(".", "/") + "/" if pkg else ""
        name = (name or _public(text)).replace("\\", "/")
        path = posixpath.normpath(name if "/" in name else prefix + name)
        debug = prefix + posixpath.basename(path)
        if (
            path.startswith(("/", "../"))
            or ":" in name
            or "\0" in name
            or path in files
            or debug in sources
        ):
            raise StopError(
                "compile_error", f"Invalid or duplicate source path {name}"
            )
        files[path] = body
        sources[debug] = body
    return Submission(job, options, code, files, sources)


class Reader(BytesIO):
    """Big-endian reader shared by class file and debugger messages."""

    def take(self, n: int) -> bytes:
        """Reads one fixed-size field.

        Args:
            n: Required byte count.

        Returns:
            The complete field.

        Raises:
            ValueError: Truncated data.
        """
        b = self.read(n)
        if len(b) != n:
            raise ValueError("Truncated Java data")
        return b

    def num(self, n: int = 2) -> int:
        """Reads a big-endian unsigned field.

        Args:
            n: Byte width.

        Returns:
            The decoded number.
        """
        return int.from_bytes(self.take(n), "big")

    def attributes(self, pool: dict[int, str]) -> dict[str, Reader]:
        """Reads length-delimited class file attributes.

        Args:
            pool: UTF-8 constants indexed from one.

        Returns:
            An independent reader per attribute.
        """
        result = {}
        for _ in range(self.num()):
            name = pool[self.num()]
            result[name] = Reader(self.take(self.num(4)))
        return result


@dataclass
class ClassFile:
    """Compiled class metadata in declaration order.

    Attributes:
        name: Binary class name.
        file: Debug path relative to its package root.
        methods: Line and bytecode offset pairs by name and descriptor.
        empty: Methods whose only instruction is a void return.
        modifiers: Source ranges and finality by method, name and parameter
            flag, or None when analysis was unavailable.
        is_plain: Source rules out final declarations without parsing.
    """

    name: str
    file: str
    methods: dict[tuple[str, str], list[tuple[int, int]]]
    empty: set[tuple[str, str]]
    modifiers: (
        dict[tuple[str, str, bool], list[tuple[int, int, bool]]] | None
    ) = None
    is_plain: bool = False

    def finality(
        self, method: tuple[str, str], name: str, start: int
    ) -> bool | None:
        """Matches a debugger scope to an unambiguous source declaration.

        Args:
            method: Method name and descriptor.
            name: Local or parameter name.
            start: First bytecode offset where the variable is live.

        Returns:
            The final modifier, or None when the evidence is inconclusive.
        """
        if self.is_plain:
            return False
        if self.modifiers is None:
            return None
        # Parameters are live on entry. A local becomes live just after
        # its initializing store, often on the next statement's line.
        position = max(0, start - 1)
        line = next(
            (
                line
                for line, offset in reversed(self.methods[method])
                if offset <= position
            ),
            None,
        )
        if line is None:
            return None
        candidates = {
            is_final
            for first, last, is_final in self.modifiers.get(
                (method[0], name, start == 0), ()
            )
            if first <= line <= last
        }
        return candidates.pop() if len(candidates) == 1 else None


def read_class(path: Path, root: Path) -> ClassFile:
    """Decodes SourceFile and Code.LineNumberTable without loading a class.

    Args:
        path: Class file emitted by javac.
        root: Compilation output directory.

    Returns:
        Executable lines per method in bytecode order.

    Raises:
        ValueError: Invalid class header or truncated data.
    """
    r = Reader(path.read_bytes())
    if r.num(4) != 0xCAFEBABE:
        raise ValueError("Invalid class file")
    r.take(4)
    count = r.num()
    pool = {}
    widths = {
        3: 4,
        4: 4,
        5: 8,
        6: 8,
        7: 2,
        8: 2,
        9: 4,
        10: 4,
        11: 4,
        12: 4,
        15: 3,
        16: 2,
        17: 4,
        18: 4,
        19: 2,
        20: 2,
    }
    i = 1
    while i < count:
        tag = r.num(1)
        if tag == 1:
            raw = r.take(r.num()).replace(b"\xc0\x80", b"\0")
            pool[i] = raw.decode("utf-8", "surrogatepass")
        else:
            r.take(widths[tag])
        i += 2 if tag in (5, 6) else 1
    r.take(6)
    r.take(2 * r.num())
    for _ in range(r.num()):
        r.take(6)
        r.attributes(pool)
    methods = {}
    empty = set()
    for _ in range(r.num()):
        r.take(2)
        key = pool[r.num()], pool[r.num()]
        code = r.attributes(pool).get("Code")
        if code is None:
            continue
        code.take(4)
        if code.take(code.num(4)) == b"\xb1":
            empty.add(key)
        code.take(8 * code.num())
        lines = code.attributes(pool).get("LineNumberTable")
        rows = methods[key] = []
        if lines:
            for _ in range(lines.num()):
                offset = lines.num()
                rows.append((lines.num(), offset))
    name = path.relative_to(root).with_suffix("").as_posix()
    source = pool[r.attributes(pool)["SourceFile"].num()]
    file = posixpath.join(posixpath.dirname(name), source)
    return ClassFile(name.replace("/", "."), file, methods, empty)


@dataclass
class Program:
    """Class files for the entry and submitted code only.

    Attributes:
        classes: Submitted classes by binary name.
        main: Selected class.
        descriptor: Selected main method signature.
    """

    classes: dict[str, ClassFile]
    main: ClassFile
    descriptor: str

    def locations(self) -> tuple[Location, ...]:
        """Lists the executable lines of each submitted class.

        Returns:
            Distinct locations sorted by path and line.
        """
        return tuple(
            sorted(
                {
                    Location(c.file, line)
                    for c in self.classes.values()
                    for rows in c.methods.values()
                    for line, _ in rows
                }
            )
        )


def program(
    sub: Submission, root: Path, checkpoint: Callable[[], None]
) -> Program:
    """Selects an entry point in the first eligible submitted file.

    Args:
        sub: Ordered source inputs.
        root: Fresh class output directory.
        checkpoint: Checks for cancellation or an expired tracing deadline.

    Returns:
        Compiled program and selected signature.

    Raises:
        StopError: Missing or ambiguous entry point, cancellation or timeout.
    """
    classes = {}
    for path in sorted(root.rglob("*.class")):
        c = read_class(path, root)
        checkpoint()
        if c.file in sub.sources:
            classes[c.name] = c
    for file in sub.sources:
        entries = [
            (c, sig)
            for c in classes.values()
            if c.file == file
            and not re.search(r"\$\d", c.name)
            and sub.job.main_class in (None, c.name)
            for name, sig in c.methods
            if name == "main" and sig in _MAIN
        ]
        if len(entries) == 1:
            return Program(classes, *entries[0])
        if entries:
            raise StopError("compile_error", f"Ambiguous main in {file}")
    raise StopError(
        "compile_error", "No matching main method in submitted sources"
    )


def classpath(sub: Submission, output: Path) -> str:
    """Builds a class lookup path independent of host CLASSPATH.

    Args:
        sub: Source request.
        output: Private class directory.

    Returns:
        Output followed by explicit dependencies.
    """
    return os.pathsep.join(map(str, (output, *sub.options["class_path"])))
