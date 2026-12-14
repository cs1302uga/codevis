# Python and tooling

All first-party Python code must follow the
[Google Python Style Guide](https://google.github.io/styleguide/pyguide.html).
Apply it to packages, scripts, tests and examples. Follow its rules for
imports, naming, type annotations, exceptions and formatting. Use four
spaces per indentation level and observe the guide's 80-column limit
and documented exceptions.

Target Python 3.14 for scripts, tests and packages. Keep the
[interpreter](../../.python-version), [Ruff](../../ruff.toml) and
[ty](../../ty.toml) targets aligned. Run the repository commands through
uv so the shell's default Python version does not change the checks.

## Full Google-style docstrings

Codevis requires a docstring for every module, class, function and method,
including constructors, overrides, private helpers and tests. Use triple
double quotes. Start with a concise summary. Leave a blank line before
further detail. A single sentence suffices only when it covers the entire
contract and no section below applies.

- Describe a module's purpose and how to use it. Explain a class's
  responsibilities and list public attributes under `Attributes:`.
  Describe properties and cached properties as attributes.
- Explain any preconditions, side effects, resource ownership and ordering
  guarantees that callers need. For tests, identify the behavior under test.
- In `Args:`, describe each parameter by name, including `*args` and
  `**kwargs` when present. Omit implicit `self` and `cls`. Explain units,
  defaults and constraints where relevant. Both `limit: Description.` and
  `limit (int): Description.` are valid. Add type information when annotations
  leave it unclear. Document explicit parameters of static methods.
- Use `Returns:` for the meaning of a result. Omit it for functions that
  only return `None`. For generators, use `Yields:` to describe each item.
- In `Raises:`, list each exception callers should expect and the
  condition that triggers it. Describe failures returned as data under
  `Returns:`. Omit sections that do not apply.

Indent section entries by four spaces. Keep documentation in sync with
signatures, behavior and tests. Reviewers must check that callers can use
the interface from its documentation alone.

```python
def _read_message(path: pathlib.Path) -> str:
    """Reads a commit message from a UTF-8 file.

    Args:
        path: File containing the proposed commit message.

    Returns:
        The message with blank lines and Git comments preserved.

    Raises:
        OSError: The file cannot be opened or read.
        UnicodeDecodeError: The message contains invalid UTF-8.
    """
    return path.read_text(encoding="utf-8")
```

## Verification

Run the commands in [AGENTS.md](../../AGENTS.md). Use the standard library
for the current checks. Keep local and CI policy in one implementation.
Use synthetic inputs in tests. Keep external processes and temporary files
inside a disposable test directory.

- Run `ruff check .` and `ruff format --check .` with the
  [pinned Ruff version](../../CONTRIBUTING.md#local-setup). Run ty on
  affected Python files. Keep imports valid outside the development tree.
- Prek and CI also run the
  [docstring checker](../../.github/scripts/check_docstrings.py).
  It parses source without importing it. Check class attributes, indirect
  exceptions, side effects and the accuracy of descriptions during review.
- Run ShellCheck for shell scripts and markdownlint for active Markdown.
  Keep historical plans, upstream licenses and frozen evidence intact.
- In M2, use a single uv workspace and lockfile. Verify exact package
  build, lint and test commands before adding them to the root instructions.
  Exercise public operations from installed distributions outside the
  workspace. A passing import from the checkout can hide a dependency.
