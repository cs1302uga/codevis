"""Checks docstring coverage beyond Ruff's public interface rules."""

import ast
import pathlib
import re
import sys

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_ARGS = re.compile(r"^Args:\n((?:[ \t]+.*(?:\n|$)|\n)*)", re.MULTILINE)


def _parameters(
    node: ast.FunctionDef | ast.AsyncFunctionDef, is_method: bool
) -> list[str]:
    """Lists parameter names as they should appear in the Args section.

    Args:
        node: Function definition to inspect.
        is_method: Whether the definition belongs directly to a class.

    Returns:
        Explicit arguments, including the stars on variadic parameters.
    """
    args = node.args
    names = [arg.arg for arg in args.posonlyargs + args.args]
    is_static_method = any(
        isinstance(d, ast.Name) and d.id == "staticmethod"
        for d in node.decorator_list
    )
    if (
        is_method
        and not is_static_method
        and names
        and names[0] in {"self", "cls"}
    ):
        names.pop(0)
    if args.vararg:
        names.append("*" + args.vararg.arg)
    names.extend(arg.arg for arg in args.kwonlyargs)
    if args.kwarg:
        names.append("**" + args.kwarg.arg)
    return names


def _result_section(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """Finds the required result heading for a concrete function body.

    Args:
        node: Function whose own return and yield statements should count.

    Returns:
        The Google section name, or None for properties and procedures.
    """
    if any(
        (isinstance(d, ast.Name) and d.id in {"property", "cached_property"})
        or (isinstance(d, ast.Attribute) and d.attr == "cached_property")
        for d in node.decorator_list
    ):
        return None
    section = None
    pending: list[ast.AST] = list(node.body)
    while pending:
        statement = pending.pop()
        if isinstance(statement, (ast.ClassDef, ast.Lambda, *_FUNCTIONS)):
            continue
        if isinstance(statement, (ast.Yield, ast.YieldFrom)):
            return "Yields"
        if isinstance(statement, ast.Return):
            return_expression = statement.value
            if return_expression is None or (
                isinstance(return_expression, ast.Constant)
                and return_expression.value is None
            ):
                continue
            section = "Returns"
        pending.extend(ast.iter_child_nodes(statement))
    return section


def check(path: pathlib.Path) -> list[str]:
    """Checks a Python file without executing it or importing its dependencies.

    Args:
        path: Source file to parse.

    Returns:
        Diagnostics for missing docstrings, parameters and result sections.

    Raises:
        OSError: The source file cannot be read.
        SyntaxError: Python cannot parse the source.
    """
    tree = ast.parse(path.read_bytes(), filename=str(path))
    parents = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    errors = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, *_FUNCTIONS)):
            continue
        label = (
            f"{path}:1: module"
            if isinstance(node, ast.Module)
            else f"{path}:{node.lineno}: {node.name}"
        )
        doc = ast.get_docstring(node)
        if not doc or not doc.strip():
            errors.append(f"{label} needs a docstring")
        elif isinstance(node, _FUNCTIONS):
            section = _ARGS.search(doc)
            entries = section[1] if section else ""
            scope = parents[node]
            while not isinstance(
                scope, (ast.Module, ast.ClassDef, *_FUNCTIONS)
            ):
                scope = parents[scope]
            for name in _parameters(node, isinstance(scope, ast.ClassDef)):
                pattern = (
                    rf"^    {re.escape(name)}(?: \([^\n]+\))?:"
                    r"(?: +|\n        )\S"
                )
                if not re.search(pattern, entries, re.MULTILINE):
                    errors.append(f"{label} needs an Args: entry for {name}")
            result = _result_section(node)
            if result and not re.search(
                rf"^{result}:\n    \S", doc, re.MULTILINE
            ):
                errors.append(f"{label} needs a {result}: section")
    return errors


if __name__ == "__main__":
    diagnostics = [
        error for arg in sys.argv[1:] for error in check(pathlib.Path(arg))
    ]
    if diagnostics:
        sys.exit("\n".join(diagnostics))
