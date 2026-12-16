"""Read Java modifiers in an isolated session worker with a private JVM."""

import hashlib
import json
import os
import pathlib
import sys
from typing import Any

import jpype

# Unmodified com.github.javaparser:javaparser-core:3.28.2 (Apache-2.0).
_PARSER = pathlib.Path(__file__).with_name("javaparser-core-3.28.2.jar")
_DIGEST = "b5499a3b1c40b16c0671fabe478c9aafeab38160c6fde74a6c13f42d86716ecd"


def _method_name(method: Any) -> str:
    """Returns the JVM name of an enclosing method or constructor.

    Args:
        method: Parsed callable declaration.

    Returns:
        The source method name or the JVM constructor name.
    """
    return (
        "<init>"
        if method.isConstructorDeclaration()
        else method.getNameAsString()
    )


def _declarations(parser: Any, ast: Any, source: str) -> list[tuple] | None:
    """Collects parameter and local modifiers from one complete parse.

    Args:
        parser: JavaParser instance in this process.
        ast: JavaParser syntax tree package.
        source: Compiled submission text.

    Returns:
        Method, binding, parameter flag, line range and finality per
        declaration, or None for an unsupported compilation unit.
    """
    parsed = parser.parse(source)
    if not parsed.isSuccessful():
        return None
    unit = parsed.getResult().get()
    declarations = []
    for method in unit.findAll(ast.body.CallableDeclaration.class_):
        for parameter in method.getParameters():
            declarations.append(
                (
                    _method_name(method),
                    parameter.getNameAsString(),
                    True,
                    method.getBegin().get().line,
                    method.getEnd().get().line,
                    parameter.isFinal(),
                )
            )
    for clause in unit.findAll(ast.stmt.CatchClause.class_):
        owner = clause.findAncestor(ast.body.CallableDeclaration.class_)
        if owner.isEmpty():
            continue
        parameter = clause.getParameter()
        declarations.append(
            (
                _method_name(owner.get()),
                parameter.getNameAsString(),
                False,
                clause.getBegin().get().line,
                clause.getEnd().get().line,
                parameter.isFinal() or parameter.getType().isUnionType(),
            )
        )
    for declaration in unit.findAll(ast.expr.VariableDeclarationExpr.class_):
        owner = declaration.findAncestor(ast.body.CallableDeclaration.class_)
        if owner.isEmpty():
            continue
        is_final = (
            declaration.isFinal()
            or declaration.getParentNode().get().isTryStmt()
        )
        for variable in declaration.getVariables():
            end = declaration.getEnd().get().line
            if variable.getInitializer().isEmpty():
                block = declaration.findAncestor(ast.stmt.BlockStmt.class_)
                if block.isPresent():
                    end = block.get().getEnd().get().line
            declarations.append(
                (
                    _method_name(owner.get()),
                    variable.getNameAsString(),
                    False,
                    declaration.getBegin().get().line,
                    end,
                    is_final,
                )
            )
    return declarations


def _main() -> None:
    """Checks the bundled parser and analyzes only the submitted text.

    Reads one JSON source map per line and returns one line per job.
    Exit before starting the JVM if the parser does not match its pin.
    """
    if (
        not _PARSER.is_file()
        or hashlib.sha256(_PARSER.read_bytes()).hexdigest() != _DIGEST
    ):
        sys.exit(2)
    # Keep JVM diagnostics out of the reply pipe.
    replies = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    jpype.startJVM(
        sys.argv[1],
        f"-Xmx{sys.argv[2]}m",
        classpath=[str(_PARSER)],
        convertStrings=True,
    )
    library = jpype.JPackage("com").github.javaparser
    settings = library.ParserConfiguration()
    settings.setLanguageLevel(
        library.ParserConfiguration.LanguageLevel.BLEEDING_EDGE
    )
    settings.setPreprocessUnicodeEscapes(True)
    parser = library.JavaParser(settings)
    with replies:
        for request in sys.stdin.buffer:
            declarations_by_path = {
                path: _declarations(parser, library.ast, source)
                for path, source in json.loads(request).items()
            }
            replies.write(json.dumps(declarations_by_path).encode() + b"\n")
            replies.flush()
            del request, declarations_by_path


if __name__ == "__main__":
    _main()
