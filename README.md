# `cs1302-pycodevis` (`pycodevis`)

Accessible, cross-platform SVG memory diagram visualizer for Java programs in
Python 3.14.

## Features (v0.1.0 PoC)

- **Cross-Platform Font Metrics**: Bundles the OFL-1.1
  [Recursive Sans and Mono](https://www.recursive.design/) variable font
  (`Recursive_VF_1.085.ttf`) and shapes text via `uharfbuzz` + `fontTools` so
  diagram measurements match across macOS, Linux, and Windows.
- **Accessible SVG Output**: Generates standalone XML 1.0–safe SVGs via stdlib
  `xml.etree.ElementTree` with `role="img"`, `aria-labelledby`,
  `aria-describedby`, `<title>`, cycle-safe `<desc>`, structured
  `<metadata data-description="1">` JSON, theme-scoped CSS, `@media print`,
  and `textLength` + `lengthAdjust="spacingAndGlyphs"`.
- **Full Java Tracing + Modern Trace Input**: Provisions JDK 21+ and builds
  pinned `cs1302-tracer` (`main` commit `087ff44`), supports one-shot tracing,
  executable breakpoint discovery, persistent `batch-trace` worker pools, and
  SHA-256 disk trace caching, as well as direct modern-format JSON trace input.
- **Swappable Deep Modules**:
  - **Layouts** (`LayoutAlgorithm`): `row-packing`, `layered`
  - **Routers** (`RoutingAlgorithm`): `orthogonal`, `curved`
  - **Themes & Color Modes** (`Theme`, `ColorMode`): `default`, `high-contrast`
    across `light`, `dark`, `auto`, and `adaptive`

## Installation & Development

Requires Python 3.14+ and [`uv`](https://docs.astral.sh/uv/):

```bash
uv sync
```

Verify formatting, Google-style linting, static typing, and tests:

```bash
uv run ruff format --check .
uv run ruff check .
uv check
uv run pytest
```

## CLI Quickstart

List built-in layouts, routers, themes, and color modes:

```bash
uv run pycodevis list
```

Render a Java program or modern trace JSON to an accessible SVG:

```bash
uv run pycodevis render Example.java -o example.svg
uv run pycodevis render Example.java -a -o steps.svg --layout layered --router curved --theme high-contrast --color-mode dark
uv run pycodevis render trace.json --string-style compact -o diagram.svg
```

Emit lossless modern JSON or discover executable breakpoint lines:

```bash
uv run pycodevis trace Example.java -o trace.json
uv run pycodevis breakpoints Example.java
```

## Python API Quickstart

```python
import pycodevis

svg_text = pycodevis.render_java(
    "public class Demo { public static void main(String[] args) { int x = 42; } }",
    render_config=pycodevis.RenderConfig(
        layout="row-packing",
        router="orthogonal",
        theme="default",
        svg_options=pycodevis.SvgOptions(color_mode="adaptive"),
    ),
)
```

For cheap palette or color-mode swaps without re-running layout or routing:

```python
trace = pycodevis.parse_modern_trace(json_text)
scene = pycodevis.build_routed_scene(trace.steps)
light_svg = pycodevis.render_scene_step(
    scene, -1, theme="default", options=pycodevis.SvgOptions(color_mode="light")
)
dark_hc_svg = pycodevis.render_scene_step(
    scene,
    -1,
    theme="high-contrast",
    options=pycodevis.SvgOptions(color_mode="dark"),
)
```

## Licensing & Attribution

- Source code is licensed under the MIT License (see `LICENSE`).
- Bundled font `Recursive_VF_1.085.ttf` is licensed under the SIL Open Font
  License 1.1 (see `src/pycodevis/assets/LICENSE-OFL.txt`).
