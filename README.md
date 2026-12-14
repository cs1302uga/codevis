# Codevis

Codevis is a Python workspace for tracing programs and drawing memory maps.
The current preview checks installation and package boundaries. The CLI
supports help and version reporting. Tracing, rendering, visualization,
breakpoint discovery and listing are still unsupported.

With uv 0.13.15 and standard CPython 3.14, run these commands from the
repository root.

```sh
uv sync --locked
uv run --locked codevis --help
uv run --locked codevis --version
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for build and verification steps
and the [migration records](docs/migration/README.md) for the original
projects and their commit mappings.
