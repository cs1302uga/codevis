"""Check local commit messages and GitHub pull requests with the same rules."""

import argparse
import io
import json
import os
import pathlib
import re
import subprocess
import tokenize

TYPES = [
    "feat",
    "fix",
    "chore",
    "docs",
    "refactor",
    "ci",
    "build",
    "perf",
    "test",
    "style",
    "revert",
]
HEADER = re.compile(
    rf"({'|'.join(TYPES)})(?:\([a-z0-9][a-z0-9._/-]*\))?!?: \S.*"
)
BRANCH = re.compile(r"(?:feat|fix|chore)/([1-9]\d*)-[a-z0-9]+(?:-[a-z0-9]+)*")
AGENTS = (
    r"\b(?:ai|claude|anthropic|cursor|codex|openai|chatgpt|copilot|"
    r"gemini|antigravity|muse|gpt(?:-\d+)?|devin|aider|windsurf)\b"
)
ATTRIBUTION = re.compile(
    rf"(?:co[- ]?authored[- ]by|signed[- ]off[- ]by|authored[- ]by|"
    rf"assisted[- ]by|reviewed[- ]by)\s*:\s*[^\n]*(?:{AGENTS}|\bagent\b)"
    r"|\bgenerated[- ]by\s*:"
    r"|\b(?:generated|created|written|built|powered|made|assisted)\s+"
    rf"(?:with|by|using)\s+[^\n]*?{AGENTS}"
    rf"|!\[[^\n\]]*{AGENTS}[^\n\]]*\]\("
    rf"|\b(?:claude|cursor|copilot|codex|gemini|muse|ai)[- ]generated\b",
    re.IGNORECASE,
)
COMMENT = re.compile(r"^\s*(?:#|//|/\*|\*)|\s+(?:#|//|/\*)\s*")
SCISSORS = "# ------------------------ >8 ------------------------"


def _has_closing_line(body: str, issue: str) -> bool:
    """Checks for a standalone issue reference outside Markdown examples.

    Args:
        body: Pull request description.
        issue: Decimal issue number from the branch.

    Returns:
        Whether a closing line occurs outside fenced or indented code.
    """
    fence = ""
    for line in body.expandtabs(4).splitlines():
        if fence:
            if re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}} *", line):
                fence = ""
        elif match := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = match[1]
        elif re.fullmatch(rf" {{0,3}}Closes #{issue} *", line, re.IGNORECASE):
            return True
    return False


def _comments(path: pathlib.Path, text: str) -> list[tuple[int, str]]:
    """Extracts source comments with one-based line numbers.

    Args:
        path: File whose extension determines the comment syntax.
        text: Source text to inspect without executing it.

    Returns:
        Numbered Python comments or likely comments in other sources.
    """
    if path.suffix == ".py":
        return [
            (token.start[0], token.string)
            for token in tokenize.generate_tokens(io.StringIO(text).readline)
            if token.type == tokenize.COMMENT
        ]
    return [
        (number, line[match.end() :])
        for number, line in enumerate(text.splitlines(), 1)
        if (match := COMMENT.search(line))
    ]


def check(
    text: str,
    source: str,
    *,
    is_subject: bool = False,
    should_check_attribution: bool = False,
) -> list[str]:
    """Checks a message against the selected contributor rules.

    Args:
        text: Message, title or comment to inspect.
        source: Label identifying the input in diagnostics.
        is_subject: Require a Conventional Commit header on the first line.
        should_check_attribution: Check for prohibited credits and badges.

    Returns:
        A diagnostic for each failed rule, or an empty list on success.
    """
    errors = []
    if is_subject and not HEADER.fullmatch(text.partition("\n")[0]):
        errors.append(
            f"{source}: expected type(scope)!: description "
            "(scope and ! optional)"
        )
    if should_check_attribution and ATTRIBUTION.search(text):
        errors.append(
            f"{source}: remove generated footers, AI credits or badges"
        )
    return errors


def check_pr(pr: dict) -> list[str]:
    """Validates a pull request and its commits in the current checkout.

    Args:
        pr: GitHub pull request payload with both revisions available locally.

    Returns:
        Metadata, commit and range diagnostics. An empty list means all
        expected commits were checked and all applicable rules passed.

    Raises:
        subprocess.CalledProcessError: Git cannot read the commit range.
    """
    errors = check(
        pr["title"], "PR title", is_subject=True, should_check_attribution=True
    )
    body = pr.get("body") or ""
    errors += check(body, "PR body", should_check_attribution=True)
    branch = pr["head"]["ref"]
    source = pr["head"].get("repo")
    author = pr.get("user") or {}
    if branch.startswith("release-please--") and not source:
        errors.append("Cannot verify the release PR source repository")
    release = (
        branch == "release-please--branches--main"
        and pr["base"].get("ref") == "main"
        and source
        and source.get("id") is not None
        and source["id"] == pr["base"]["repo"]["id"]
        and author.get("type") == "Bot"
        and author.get("login") == "github-actions[bot]"
        and pr["title"].startswith("chore")
    )
    if not release:
        match = BRANCH.fullmatch(branch)
        if not match:
            errors.append(
                "Expected feat/123-slug, fix/123-slug or chore/123-slug"
            )
        elif not _has_closing_line(body, match[1]):
            errors.append(f"Add a line 'Closes #{match[1]}' to the PR body")
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    messages = (
        subprocess.check_output(
            ["git", "log", "--format=%B", "-z", f"{base}..{head}", "--"],
        )
        .decode("utf-8", errors="replace")
        .split("\0")
    )
    if len(messages) - 1 != pr["commits"]:
        errors.append("Could not verify the complete PR commit range")
    for index, message in enumerate(messages[:-1], start=1):
        errors += check(
            message,
            f"commit {index}",
            is_subject=True,
            should_check_attribution=True,
        )
    return errors


def main() -> None:
    """Checks command-line files or a PR event from GITHUB_EVENT_PATH.

    Raises:
        SystemExit: Arguments are invalid or policy checks fail.
        OSError: An input file or the Git executable is inaccessible.
        UnicodeDecodeError: Input text cannot be decoded.
        json.JSONDecodeError: The event file contains invalid JSON.
        subprocess.CalledProcessError: Git cannot read the commit range.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", choices=("pr", "subject", "attribution", "comments")
    )
    parser.add_argument("paths", nargs="*", type=pathlib.Path)
    args = parser.parse_args()
    if args.mode == "pr":
        event = json.loads(
            pathlib.Path(os.environ["GITHUB_EVENT_PATH"]).read_text()
        )
        errors = check_pr(event["pull_request"])
    else:
        if not args.paths:
            parser.error("provide a file to check")
        errors = []
        for path in args.paths:
            text = path.read_text(encoding="utf-8")
            if args.mode == "comments":
                for line_number, comment in _comments(path, text):
                    errors += check(
                        comment,
                        f"{path}:{line_number}",
                        should_check_attribution=True,
                    )
            else:
                lines = []
                for line in text.splitlines():
                    if line == SCISSORS:
                        break
                    if not line.startswith("#"):
                        lines.append(line)
                message = "\n".join(lines)
                errors += check(
                    message,
                    str(path),
                    is_subject=args.mode == "subject",
                    should_check_attribution=args.mode == "attribution",
                )
    if errors:
        raise SystemExit("\n".join(errors))


if __name__ == "__main__":
    main()
