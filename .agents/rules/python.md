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

## Naming conventions

Apply these rules when writing, editing or reviewing Python. Check names
manually where Ruff cannot enforce the conventions.

### Formatting and casing

- Use `snake_case` for variables and functions. Never use `camelCase`.
- Use `UPPER_SNAKE_CASE` for module constants such as `MAX_RETRIES`.
- Prefix internal module names and private class or instance attributes
  with one underscore, as in `_cache`, `_retry_count` and `_DEFAULT_TIMEOUT_MS`.
- Append one underscore to avoid a Python keyword, as in `class_` or `from_`.

### Safety and readability

- Never shadow built-ins such as `list`, `dict`, `str`, `int`, `id`, `type`
  or `input`. Choose a specific name such as `user_id` or use a trailing
  underscore. Avoid bare `file`. Use `file_path` or `source_stream`.
- Use `_` for unused loop counters and discarded unpacked values, as in
  `for _ in range(5)` and `first, _, last = parts`.
- Never use the single letters `l`, `O` or `I`. Other single-letter names
  are allowed only in comprehensions, lambdas or loops spanning at most
  three lines.
- Reject vague fillers such as `data`, `info`, `val`, `value`, `item`,
  `temp`, `tmp`, `res` and `obj` during review. Use specific names such as
  `source_bytes` or `trace_result`. Spell out words such as `current_date`
  instead of using cryptic abbreviations such as `cur_dt`.

### Local variable names

Review every local binding in each function or method you change. Include
parameters, intermediate results, unpacked values, loop and comprehension
targets, and names bound by `with`, `except` or `:=`. Apply the same rules
inside nested functions and lambdas.

- Read each name where it is used. If you have to look up the assignment
  to tell what it represents, rename it. A short scope alone does not
  justify a cryptic abbreviation. Keep the exceptions above for `_` and
  short-lived single letters.
- Distinguish values that appear together. For example, use
  `triggering_thread_id` for the thread that caused a stop and `thread_id`
  for the thread currently being inspected. Use `object_id_bytes` for the
  width of an object ID and `object_id` for the ID itself.
- Spell out protocol terms in local names. In a debugger event, use
  `thread_id`, `type_id`, `method_id`, `signature` and `exception_id` in
  place of `tid`, `cls`, `mid`, `sig` and `exc`. Keep `cls` for the class
  parameter of a class method. Preserve required external field names.

### Semantic conventions

- Start boolean names with `is_`, `has_`, `can_` or `should_`. Prefer
  positive names such as `is_ready` over `is_not_ready`.
- Use plural nouns for lists, sets and tuples, such as `active_users`
  and `error_messages`. Omit container suffixes such as `_list` and `_arr`.
- Show the key and the mapped result in dictionary names such as
  `user_by_id` and `scores_by_player`.
- Give raw measurements a unit suffix, as in `timeout_seconds`,
  `max_size_bytes` and `distance_pixels`.
- Use type annotations instead of Hungarian notation. Write
  `names: list[str]` instead of `str_names`.

### Public APIs and external formats

Preserve names required by an existing public API or external format.
For example, read the JSON key `elapsedMillis` into `elapsed_ms`.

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
for contributor checks. Keep local and CI policy in one implementation.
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
- Keep one uv workspace and lockfile. Verify exact package
  build, lint and test commands before adding them to the root instructions.
  Exercise public operations from installed distributions outside the
  workspace. A passing import from the checkout can hide a dependency.
