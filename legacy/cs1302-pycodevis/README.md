# `cs1302-pycodevis` (`pycodevis`)

Memory map visualizer for Java programs in Python 3.14. It traces Java
source files or reads `cs1302-tracer` JSON traces and renders accessible SVG
diagrams, with optional PNG, WebP, and JPEG output.

## Demo

Rendering [`Example.java`](docs/assets/Example.java) with the CLI (recorded
from [`docs/assets/cli-demo.tape`](docs/assets/cli-demo.tape)):

![Terminal screencast running pycodevis render Example.java -o example.svg](docs/assets/cli-demo.gif)

Outputted SVG ([`docs/assets/example.svg`](docs/assets/example.svg)):

![Memory map generated for Example.java showing main:10, Example$Person, String, and int[] objects](docs/assets/example.svg)

## How it works

Text metrics come from the bundled
[Recursive Sans and Mono](https://www.recursive.design/) variable font
(`Recursive_VF_1.085.ttf`) shaped with `uharfbuzz` and `fontTools`, so box
sizes and baselines match across macOS, Linux, and Windows.
Custom font engines accept local TTF, OTF, and WOFF2 files through the Python
API. WOFF2 decoding is included in the core installation.

SVG output is built with the standard library's `xml.etree.ElementTree`. Each
SVG is XML 1.0–safe and embeds theme-scoped CSS, `@media print` rules, and
`textLength` (`lengthAdjust="spacingAndGlyphs"`), along with accessibility
metadata: `role="img"`, `aria-labelledby`, `aria-describedby`, `<title>`, a
cycle-safe `<desc>`, and structured `<metadata data-description="1">` JSON.
When the optional `[raster]` extra is installed, `pycodevis` also writes PNG,
WebP (lossless by default), and JPEG (`4:4:4`) images carrying the same title
and description as UTF-8 metadata.

For `.java` inputs, `pycodevis` provisions JDK 21+ and builds a pinned
`cs1302-tracer` (`main` commit `91c34ec`). It supports one-shot tracing,
executable breakpoint discovery, persistent `batch-trace` worker pools, and
SHA-256 disk trace caching, in addition to accepting modern-format trace JSON
directly.

## Built-in registries

Output, layout, routing, and theme stages are backed by registries so callers
can swap or register custom implementations:

| Stage | Protocol | Built-ins |
|---|---|---|
| Output formats | `OutputRenderer` | `svg` (core); `png`, `webp`, `jpeg` (`[raster]`) |
| Layouts | `LayoutAlgorithm` | `row-packing`, `layered` |
| Routers | `RoutingAlgorithm` | `orthogonal`, `curved` |
| Themes | `Theme` | `default`, `high-contrast` |

SVG output supports `light`, `dark`, `auto`, and `adaptive` color modes;
raster outputs render in `light` or `dark`.

## Installation and development

Requires Python 3.14+ and [`uv`](https://docs.astral.sh/uv/). The development
environment includes the optional `[raster]` extra:

```bash
uv sync
```

When installing as a package with PNG, WebP, and JPEG support:

```bash
pip install 'cs1302-pycodevis[raster]'
```

Check formatting, linting, types, dependencies, and tests:

```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check .
uv run --locked deptry .
uv run pytest
```

Deptry checks production imports against core and optional dependencies using
the locked development environment. Tests are excluded; unused development
tools are not reported.

## CLI quickstart

List registered output formats, layouts, routers, themes, and color modes:

```bash
uv run pycodevis list
```

Render a Java program or modern trace JSON to SVG, PNG, WebP, or JPEG:

```bash
uv run pycodevis render Example.java -o example.svg
uv run pycodevis render Example.java -o example.webp --color-mode dark
uv run pycodevis render Example.java -a -o steps.png --layout layered --router curved --theme high-contrast --color-mode dark
uv run pycodevis render trace.json --string-style compact -o diagram.jpg --quality 92
```

Emit modern trace JSON or list executable breakpoint lines:

```bash
uv run pycodevis trace Example.java -o trace.json
uv run pycodevis breakpoints Example.java
```

## Python API

```python
import pycodevis

source = """
public class Demo {
    public static void main(String[] args) {
        int x = 42;
    }
}
"""

result = pycodevis.render_java(
    source,
    render_config=pycodevis.RenderConfig(
        layout="row-packing",
        router="orthogonal",
        theme="default",
        output=pycodevis.SvgOptions(color_mode="adaptive"),
    ),
)
svg_text = result.text
result.save("demo.svg")
```

To use the Recursive WOFF2 file with the same typography:

```python
from pathlib import Path

engine = pycodevis.FontMetricsEngine(font_path=Path("Recursive_VF_1.085.woff2"))
result = pycodevis.render_java(
    source,
    render_config=pycodevis.RenderConfig(font_engine=engine),
)
result.save("demo.svg")
```

`FontMetricsEngine(font_bytes=...)` also accepts TTF/OTF or WOFF2 bytes. The
format is detected from the contents. For other fonts, supply a custom theme
whose `FontStyle.family` and variation axes match the font; static fonts need
empty variation settings. The default theme requests Recursive's `MONO` and
`wght` axes. WOFF1 and font collections are unsupported.

WOFF2 is decoded once into uncompressed font data. `FontSource.data` and its
SHA-256 describe that decoded data, which can differ across fontTools versions.
Existing TTF/OTF bytes are retained unchanged. Saved scenes retain the decoded
font and do not need the original WOFF2 file. SVG retains accessible text and
does not embed the font: the viewer must provide it. Raster outputs use the
supplied font's outlines.

Build a routed scene once to reuse layout and routing across themes, color
modes, or output formats:

```python
trace = pycodevis.parse_modern_trace(json_text)
scene = pycodevis.build_routed_scene(trace.steps)
light_svg = pycodevis.render_scene_step(
    scene, -1, theme="default", options=pycodevis.SvgOptions(color_mode="light")
).text
dark_webp = pycodevis.render_scene_step(
    scene,
    -1,
    theme="high-contrast",
    options=pycodevis.WebpOptions(color_mode="dark"),
)
dark_webp.save("diagram.webp")
```

## Authors and Maintainers

- Michael E. Cotterell <mepcotterell@gmail.com>

## Licensing

- Source code: MIT License (`LICENSE`).
- Bundled font `Recursive_VF_1.085.ttf`: SIL Open Font License 1.1
  (`src/pycodevis/assets/LICENSE-OFL.txt`).
