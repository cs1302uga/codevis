"""Checks release metadata or updates it with --write at the root."""

import argparse
import json
import pathlib
import re
import subprocess
import tomllib

_CORE = "codevis-core"
_RENDERER = "codevis-renderer-memory-map"
_TRACER = "codevis-tracer-java"
_PROJECTS = {
    "pyproject.toml": ("codevis", (_CORE, _RENDERER, _TRACER)),
    "packages/core/pyproject.toml": (_CORE, ()),
    "packages/renderer-memory-map/pyproject.toml": (_RENDERER, (_CORE,)),
    "packages/tracer-java/pyproject.toml": (_TRACER, ()),
}


def _proposal() -> tuple[str, str]:
    """Reads the proposed version and computes the next minor boundary.

    Returns:
        The coordinated version and its exclusive upper bound.

    Raises:
        ValueError: The version is invalid or the release inputs disagree.
        OSError: A release input cannot be read.
    """
    version = pathlib.Path("version.txt").read_text(encoding="utf-8").strip()
    manifest = pathlib.Path(".release-please-manifest.json")
    if json.loads(manifest.read_bytes()) != {".": version}:
        raise ValueError("Release manifest disagrees with version.txt")
    if not re.fullmatch(
        r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version
    ):
        raise ValueError("Expected a major.minor.patch version in version.txt")
    major, minor, _ = version.split(".")
    return version, f"{major}.{int(minor) + 1}.0"


def _updated(path: pathlib.Path, version: str, ceiling: str) -> str:
    """Updates only the workspace's literal version and dependency strings.

    Args:
        path: Relative path to one workspace project.
        version: Proposed coordinated version.
        ceiling: Exclusive next minor version.

    Returns:
        Project text with the required metadata.

    Raises:
        ValueError: The dependency graph or file layout is unexpected.
        OSError: The file cannot be read.
    """
    name, dependencies = _PROJECTS[path.as_posix()]
    text = path.read_text(encoding="utf-8")
    project = tomllib.loads(text)["project"]
    if project["name"] != name:
        raise ValueError(f"{path}: expected project {name}")
    old = f'version = "{project["version"]}"'
    if text.count(old) != 1:
        raise ValueError(f"{path}: ambiguous version field")
    text = text.replace(old, f'version = "{version}"')
    expected = list(dependencies)
    for requirement in project["dependencies"]:
        package = re.split(r"[^a-zA-Z0-9._-]", requirement.strip(), maxsplit=1)[
            0
        ]
        package = re.sub(r"[-_.]+", "-", package.lower())
        if package != "codevis" and not package.startswith("codevis-"):
            continue
        literal = f'"{requirement}"'
        if (
            package not in expected
            or text.count(literal) != 1
            or not re.fullmatch(
                r"codevis-[a-z-]+>=[0-9.]+,<[0-9.]+", requirement
            )
        ):
            raise ValueError(f"{path}: unexpected dependency {requirement}")
        expected.remove(package)
        text = text.replace(literal, f'"{package}>={version},<{ceiling}"')
    if expected:
        raise ValueError(f"{path}: missing dependencies {expected}")
    return text


def main() -> None:
    """Checks the proposal or updates all four projects and the lockfile.

    Raises:
        SystemExit: Inputs disagree or uv cannot verify or update the lock.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write", action="store_true", help="update projects and run uv lock"
    )
    args = parser.parse_args()
    try:
        version, ceiling = _proposal()
        changes = {}
        for name in _PROJECTS:
            path = pathlib.Path(name)
            updated = _updated(path, version, ceiling)
            if path.read_text(encoding="utf-8") != updated:
                changes[path] = updated
        if changes and not args.write:
            raise SystemExit(
                "Stale release metadata in " + ", ".join(map(str, changes))
            )
        for path, text in changes.items():
            path.write_text(text, encoding="utf-8")
        command = ["uv", "lock"]
        if not args.write:
            command.append("--check")
        subprocess.run(command, check=True)
    except (
        KeyError,
        ValueError,
        OSError,
        subprocess.CalledProcessError,
    ) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
