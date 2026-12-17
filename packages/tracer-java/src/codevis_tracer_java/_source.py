"""Prepare submitted sources and read executable locations from javac output."""

import dataclasses
import io
import os
import pathlib
import posixpath
import re
import stat
from collections.abc import Callable
from typing import Any

from codevis_tracer_java import _model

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


@dataclasses.dataclass
class Submission:
    """Source bytes fixed for one submission.

    Attributes:
        job: Original request.
        options: Resolved job settings.
        code: Original or combined text.
        files: Submission paths and text.
        sources: Text indexed by package-relative debug path.
    """

    job: _model.Job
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
    for declaration in _DECL.finditer(text):
        if declaration[1]:
            if not depth:
                names.append(declaration[1])
        else:
            depth += 1 if declaration[0] == "{" else -1
    if len(names) != 1:
        raise _model.StopError(
            "compile_error", "Expected one public top-level type"
        )
    return names[0] + ".java"


def prepare(job: _model.Job, options: dict[str, Any]) -> Submission:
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
        options[key] = tuple(pathlib.Path(p).resolve() for p in options[key])
    cap = options["max_source_bytes"]
    items = []
    total_bytes = 0
    if job.source is not None:
        items.append(("", job.source))
        total_bytes = len(job.source.encode())
    else:
        for path in job.paths:
            with pathlib.Path(path).open("rb") as source_stream:
                source_bytes = (
                    source_stream.read()
                    if cap is None
                    else source_stream.read(cap - total_bytes + 1)
                )
            total_bytes += len(source_bytes)
            if cap and total_bytes > cap:
                raise _model.StopError("source_limit")
            items.append(
                (pathlib.Path(path).name, source_bytes.decode("utf-8"))
            )
    if cap and total_bytes > cap:
        raise _model.StopError("source_limit")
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
        raise _model.StopError("source_file_limit")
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
            raise _model.StopError(
                "compile_error", f"Invalid or duplicate source path {name}"
            )
        files[path] = body
        sources[debug] = body
    return Submission(job, options, code, files, sources)


class Reader(io.BytesIO):
    """Big-endian reader shared by class file and debugger messages."""

    def take(self, byte_count: int) -> bytes:
        """Reads one fixed-size field.

        Args:
            byte_count: Required byte count.

        Returns:
            The complete field.

        Raises:
            ValueError: Truncated data.
        """
        chunk = self.read(byte_count)
        if len(chunk) != byte_count:
            raise ValueError("Truncated Java data")
        return chunk

    def num(self, byte_count: int = 2) -> int:
        """Reads a big-endian unsigned field.

        Args:
            byte_count: Byte width.

        Returns:
            The decoded number.
        """
        return int.from_bytes(self.take(byte_count), "big")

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


@dataclasses.dataclass
class ClassFile:
    """Compiled class metadata in declaration order.

    Attributes:
        name: Binary class name.
        source_path: Debug path relative to its package root.
        methods: Line and bytecode offset pairs by name and descriptor.
        empty: Methods whose only instruction is a void return.
        has_generic_locals: The compiler emitted a local variable type table.
        member_by_binary_name: Enclosing class and simple name for each
            named member class, using JVM internal names.
        lambda_methods: Synthetic lambda implementations emitted by javac.
        expression_by_line: Unambiguous parameter names and expression text.
        modifiers: Source ranges and finality by method, name and parameter
            flag, or None when analysis was unavailable.
        is_plain: Source rules out final declarations without parsing.
    """

    name: str
    source_path: str
    methods: dict[tuple[str, str], list[tuple[int, int]]]
    empty: set[tuple[str, str]]
    has_generic_locals: bool
    member_by_binary_name: dict[str, tuple[str, str]]
    lambda_methods: set[tuple[str, str]]
    expression_by_line: dict[int, tuple[list[str], str]] = dataclasses.field(
        default_factory=dict
    )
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


def constant_pool(
    reader: Reader, constant_count: int
) -> tuple[dict[int, str], dict[int, int], set[tuple[str, str, str]]]:
    """Reads class constants from javac or a debugger constant pool reply.

    Args:
        reader: Stream positioned at the first constant.
        constant_count: Pool size including the unused index zero.

    Returns:
        Text by index, name indices by class and referenced lambda targets
        as owner, method name and descriptor triples.

    Raises:
        ValueError: Truncated constant.
        KeyError: Unknown tag or invalid index.
    """
    text_by_index = {}
    name_index_by_class = {}
    method_indices = []
    signature_by_index = {}
    width_bytes_by_tag = {
        3: 4,
        4: 4,
        5: 8,
        6: 8,
        8: 2,
        9: 4,
        15: 3,
        16: 2,
        17: 4,
        18: 4,
        19: 2,
        20: 2,
    }
    pool_index = 1
    while pool_index < constant_count:
        tag = reader.num(1)
        if tag == 1:
            encoded = reader.take(reader.num()).replace(b"\xc0\x80", b"\0")
            text_by_index[pool_index] = encoded.decode("utf-8", "surrogatepass")
        elif tag == 7:
            name_index_by_class[pool_index] = reader.num()
        elif tag in (10, 11):
            method_indices.append((reader.num(), reader.num()))
        elif tag == 12:
            signature_by_index[pool_index] = reader.num(), reader.num()
        else:
            reader.take(width_bytes_by_tag[tag])
        pool_index += 2 if tag in (5, 6) else 1
    targets = set()
    for owner_index, signature_index in method_indices:
        name_index, descriptor_index = signature_by_index[signature_index]
        name = text_by_index[name_index]
        if name.startswith("lambda$"):
            owner = text_by_index[name_index_by_class[owner_index]]
            targets.add((owner, name, text_by_index[descriptor_index]))
    return text_by_index, name_index_by_class, targets


def read_class(path: pathlib.Path, root: pathlib.Path) -> ClassFile:
    """Reads locations and declaration metadata without loading a class.

    Args:
        path: Class file emitted by javac.
        root: Compilation output directory.

    Returns:
        Executable lines per method in bytecode order.

    Raises:
        ValueError: Invalid class header or truncated data.
    """
    reader = Reader(path.read_bytes())
    if reader.num(4) != 0xCAFEBABE:
        raise ValueError("Invalid class file")
    reader.take(4)
    text_by_index, name_index_by_class, _ = constant_pool(reader, reader.num())
    reader.take(6)
    reader.take(2 * reader.num())
    for _ in range(reader.num()):
        reader.take(6)
        reader.attributes(text_by_index)
    lines_by_method = {}
    empty_methods = set()
    has_generic_locals = False
    lambda_methods = set()
    for _ in range(reader.num()):
        flags = reader.num()
        method = text_by_index[reader.num()], text_by_index[reader.num()]
        if flags & 0x1000 and method[0].startswith("lambda$"):
            lambda_methods.add(method)
        code = reader.attributes(text_by_index).get("Code")
        if code is None:
            continue
        code.take(4)
        if code.take(code.num(4)) == b"\xb1":
            empty_methods.add(method)
        code.take(8 * code.num())
        code_attributes = code.attributes(text_by_index)
        if "LocalVariableTypeTable" in code_attributes:
            has_generic_locals = True
        lines = code_attributes.get("LineNumberTable")
        rows = lines_by_method[method] = []
        if lines:
            for _ in range(lines.num()):
                offset = lines.num()
                rows.append((lines.num(), offset))
    name = path.relative_to(root).with_suffix("").as_posix()
    attributes = reader.attributes(text_by_index)
    source = text_by_index[attributes["SourceFile"].num()]
    source_path = posixpath.join(posixpath.dirname(name), source)
    member_by_binary_name = {}
    inner_classes = attributes.get("InnerClasses")
    if inner_classes:
        for _ in range(inner_classes.num()):
            inner_index = inner_classes.num()
            outer_index = inner_classes.num()
            simple_index = inner_classes.num()
            inner_classes.take(2)
            if outer_index and simple_index:
                binary_name = text_by_index[name_index_by_class[inner_index]]
                member_by_binary_name[binary_name] = (
                    text_by_index[name_index_by_class[outer_index]],
                    text_by_index[simple_index],
                )
    return ClassFile(
        name.replace("/", "."),
        source_path,
        lines_by_method,
        empty_methods,
        has_generic_locals,
        member_by_binary_name,
        lambda_methods,
    )


@dataclasses.dataclass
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

    def locations(self) -> tuple[_model.Location, ...]:
        """Lists the executable lines of each submitted class.

        Returns:
            Distinct locations sorted by path and line.
        """
        return tuple(
            sorted(
                {
                    _model.Location(c.source_path, line)
                    for c in self.classes.values()
                    for rows in c.methods.values()
                    for line, _ in rows
                }
            )
        )


def program(
    sub: Submission, root: pathlib.Path, checkpoint: Callable[[], None]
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
        compiled_class = read_class(path, root)
        checkpoint()
        if compiled_class.source_path in sub.sources:
            classes[compiled_class.name] = compiled_class
    for source_path in sub.sources:
        entries = [
            (candidate, signature)
            for candidate in classes.values()
            if candidate.source_path == source_path
            and not re.search(r"\$\d", candidate.name)
            and sub.job.main_class in (None, candidate.name)
            for name, signature in candidate.methods
            if name == "main" and signature in _MAIN
        ]
        if len(entries) == 1:
            return Program(classes, *entries[0])
        if entries:
            raise _model.StopError(
                "compile_error", f"Ambiguous main in {source_path}"
            )
    raise _model.StopError(
        "compile_error", "No matching main method in submitted sources"
    )


def class_path_error(submission: Submission) -> dict[str, str] | None:
    """Checks explicit dependencies that javac could silently ignore.

    Args:
        submission: Original job and its resolved class path.

    Returns:
        The first missing entry with both path spellings, or None.
    """
    options = submission.job.options
    if options is None:
        return None
    entries = options.values.get("class_path", ())
    for entry, path in zip(
        entries, submission.options["class_path"], strict=True
    ):
        # The Java launcher expands a final wildcard to the directory's JARs.
        target = path.parent if path.name == "*" else path
        try:
            mode = target.stat().st_mode
            if path.name != "*" or stat.S_ISDIR(mode):
                continue
        except FileNotFoundError, NotADirectoryError:
            pass
        except OSError:
            # Leave other filesystem errors to the compiler and launcher.
            continue
        return {"entry": str(entry), "path": str(path), "reason": "not_found"}
    return None


def classpath(sub: Submission, output: pathlib.Path) -> str:
    """Builds a class lookup path independent of host CLASSPATH.

    Args:
        sub: Source request.
        output: Private class directory.

    Returns:
        Output followed by explicit dependencies.
    """
    return os.pathsep.join(map(str, (output, *sub.options["class_path"])))
