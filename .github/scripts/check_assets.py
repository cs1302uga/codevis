"""Compare shared agent instructions and scripts with their license registry."""

import pathlib
import sys

COLUMNS = [
    "Asset Name",
    "Local Path",
    "Upstream Source & Version",
    "Author",
    "SPDX License",
    "License File",
    "Modifications",
]


def audit(root: pathlib.Path) -> list[str]:
    """Checks agent assets against the attribution registry.

    Args:
        root: Repository directory containing the .agents workspace.

    Returns:
        Registry and license diagnostics, or an empty list on success.
        The audit checks file presence and metadata, not legal sufficiency.

    Raises:
        OSError: A registry or license file cannot be read.
        UnicodeDecodeError: The registry contains invalid UTF-8.
    """
    agents = root / ".agents"
    registry = agents / "licenses/ATTRIBUTIONS.md"
    lines = registry.read_text(encoding="utf-8").splitlines()
    rows = [
        [value.strip().strip("`") for value in line.strip("|").split("|")]
        for line in lines
        if line.startswith("|")
    ]
    if len(rows) < 2 or rows[0] != COLUMNS:
        return ["Expected the seven attribution columns"]
    files = {
        path.relative_to(root).as_posix()
        for path in agents.rglob("*")
        if path.is_file()
        and path.relative_to(agents).parts[0] not in {"memory", "licenses"}
        and "__pycache__" not in path.parts
    }
    listed = set()
    errors = []
    for row in rows[2:]:
        if len(row) != len(COLUMNS) or not all(row):
            errors.append("Incomplete registry entry")
            continue
        name, path, source, _author, spdx, license_path, _changes = row
        if path in listed:
            errors.append(f"Duplicate entry: {path}")
        listed.add(path)
        if source == "First-party":
            continue
        if " " not in source or not source.startswith("https://"):
            errors.append(f"{name}: provide an upstream URL and version")
        if spdx in {"NOASSERTION", "NONE", "TBD"}:
            errors.append(f"{name}: confirm the license")
        license_file = root / license_path
        if (
            license_file.parent != agents / "licenses"
            or license_file.suffix != ".LICENSE"
            or not license_file.is_file()
            or license_file.is_symlink()
            or not license_file.read_bytes().strip()
        ):
            errors.append(f"{name}: preserve a nonempty upstream .LICENSE file")
    errors.extend(f"Unregistered: {path}" for path in sorted(files - listed))
    errors.extend(f"Missing: {path}" for path in sorted(listed - files))
    return errors


if __name__ == "__main__":
    problems = audit(pathlib.Path.cwd())
    if problems:
        sys.exit("\n".join(problems))
    print("Agent registry matches the workspace.")
