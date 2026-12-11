# WOFF2 implementation results

Completed December 10, 2026, against base `ce929f2`. Implementation follows
the approved [plan](/Users/mepcotterell/devel/cs1302-pycodevis/docs/plans/woff2/implementation_plan.md).
Verification was completed before committing the implementation.

## Delivered behavior

`FontMetricsEngine(font_path=...)` and `FontMetricsEngine(font_bytes=...)`
now accept single-face WOFF2 alongside TTF/OTF. Input detection uses the
signature, including when a filename has the wrong extension. The engine
normalizes WOFF2 once into SFNT before fontTools and HarfBuzz consume it.
Existing TTF/OTF bytes pass through unchanged.

Engine-produced `FontSource` objects retain normalized bytes and their hash.
Timestamp recalculation is disabled. Existing cache reuse, source and scene
pickling, and the bundled-font compact pickle remain intact. Restored scenes
render without the original WOFF2 file or decoder. No public fields, CLI
flags, or renderer interfaces changed.

WOFF1, collections, and zero-glyph faces fail explicitly. Decode and metadata
failures become `FontMetricsError` with their causes preserved. fontTools
resources close on success and failure. The upstream bounded decompressor is
used through the core dependency `fonttools[woff]>=4.69.1`.

The lock adds Brotli and zopfli plus interpreter-specific Brotli dependencies;
all previously locked package versions remain unchanged. The original
Recursive WOFF2 and OFL notice are offline test fixtures with pinned provenance.
The wheel excludes the fixture; the source archive includes it and its notice.

## Verification

- Full suite: **184 passed**, including real-tracer integration tests.
- Focused font/raster suite: **40 passed**. The initial WOFF2 regressions failed
  before the fix on incorrect vertical metrics, demonstrating the original bug.
- Static/variable TrueType, CFF, and CFF2: metrics, shaping, and outlines agree
  with independent SFNT controls; variable axes produce actual outline changes.
- Controlled timestamp changes preserve normalized identity. Source/scene
  restoration, cache reuse, and fresh-process PNG rendering pass with Brotli
  imports blocked. Recursive WOFF2 and TTF produce identical SVG and PNG bytes.
- Corruption, truncation, malformed metadata, missing decoder, unsupported
  containers, and oversized declarations fail. Advisory size differences pass.
- Ruff formatting, Ruff lint, ty, deptry, lock consistency, and authored-file
  whitespace checks pass. The staged upstream OFL notice retains its original
  trailing space on line 21 to preserve its verified bytes. Wheel and source
  archive builds succeed.
- An isolated installation of the built core wheel loads WOFF2 and produces
  reference-identical accessible SVG with neither Pillow nor resvg installed.

The first installation probe used `--no-project` alone and detected inherited
raster packages. Adding `--isolated` supplied the intended clean environment;
the same probe then passed without application changes. Both records are kept.
The final diff review found no remaining correctness or scope issues.

## Documented limits

Verification ran on macOS arm64 with Python 3.14.6; Linux and Windows were not
tested. Normalized byte hashes are stable under the tested dependencies, not
promised across fontTools versions. A serialized custom source stores the
larger uncompressed font. SVG retains accessible text and does not embed the
font, so viewers still need it available. Custom typography must match the
font's family and supported axes. Upstream decompression bounds are not a
general process resource sandbox.

## Implementation and verification sources

Command records contain arguments, stdin, stdout, stderr, and exit status.
Evidence under `/tmp` is local verification output and may be cleaned by the
operating system; the repository tests remain the reproducible checks.

<!-- markdownlint-disable MD013 -->

| Source | Implementation | Verification |
| --- | --- | --- |
| [Font loading](/Users/mepcotterell/devel/cs1302-pycodevis/src/pycodevis/fonts.py:371), [source contract](/Users/mepcotterell/devel/cs1302-pycodevis/src/pycodevis/fonts.py:117) | One normalization point, unchanged SFNT bytes, consistent errors and cleanup. | Direct code review. |
| [Core dependency](/Users/mepcotterell/devel/cs1302-pycodevis/pyproject.toml:20), [lockfile](/Users/mepcotterell/devel/cs1302-pycodevis/uv.lock), [README example](/Users/mepcotterell/devel/cs1302-pycodevis/README.md:136) | Standard install and documented use. | No additional CLI or renderer changes. |
| [Font tests](/Users/mepcotterell/devel/cs1302-pycodevis/tests/test_fonts.py:26), [synthetic fixtures](/Users/mepcotterell/devel/cs1302-pycodevis/tests/_font_fixtures.py), [rendering test](/Users/mepcotterell/devel/cs1302-pycodevis/tests/test_raster_output.py:630) | Regression and format coverage. | Geometry, identity, errors, serialization and actual rendering. |
| [Fixture provenance](/Users/mepcotterell/devel/cs1302-pycodevis/tests/fixtures/fonts/README.md), [OFL notice](/Users/mepcotterell/devel/cs1302-pycodevis/tests/fixtures/fonts/LICENSE-OFL.txt) | Original font and notice retained. | Pinned hash and offline source. |
| [Initial regression](/tmp/pycodevis-woff2-implementation/red-woff2.json), [focused suite](/tmp/pycodevis-woff2-implementation/integration.json), [full suite](/tmp/pycodevis-woff2-implementation/full-pytest.json) | Before/after evidence. | Initial failures; 40 focused and 184 total passing tests. |
| [Formatting](/tmp/pycodevis-woff2-implementation/ruff-format-final.json), [lint](/tmp/pycodevis-woff2-implementation/ruff-check.json), [types](/tmp/pycodevis-woff2-implementation/ty.json), [dependencies](/tmp/pycodevis-woff2-implementation/deptry.json), [lock](/tmp/pycodevis-woff2-implementation/lock.json), [whitespace](/tmp/pycodevis-woff2-implementation/diff-check.json) | Project quality gates. | All exit successfully. |
| [Build](/tmp/pycodevis-woff2-implementation/build-final.json), [package inspection](/tmp/pycodevis-woff2-implementation/package-inspection.json), [inspection script](/tmp/pycodevis-woff2-implementation/inspect_package.py) | Wheel metadata, fixtures, bundled font, dependency scope. | Correct contents and no unrelated version upgrades. |
| [Initial install probe](/tmp/pycodevis-woff2-implementation/core-wheel-smoke.json), [isolated install](/tmp/pycodevis-woff2-implementation/core-wheel-smoke-isolated.json), [probe script](/tmp/pycodevis-woff2-implementation/package_smoke.py) | Standard core installation. | Initial environment contamination detected; isolated wheel works without raster extras. |

## Approved research sources

The approved plan's source table is carried forward below.

| Source | Architecture and identity | Verification | Decision contribution |
| --- | --- | --- | --- |
| [Codex independent proposal](/tmp/woff2-independent-research.ylOCO2/implementation_plan.md) | Engine normalization; SFNT source contract. | Static/variable TrueType and CFF/CFF2, raster/serialization probes. | Upstream core extra; preserve public source constructor. |
| [Muse independent proposal](/tmp/woff2-research-muse/proposal.md) | Same input point and stored-byte digest. | Silent fallback, timestamp behavior, malformed input, dependency matrix. | Direct Brotli and stricter source validation considered but not selected. |
| [Codex primary experiment](/tmp/woff2-independent-research.ylOCO2/experiment.json), [Muse engine experiment](/tmp/woff2-research-muse/evidence/05_exp3_with_brotli.json) | Same normalized data for both parsers. | Independent reproductions of broken direct WOFF2 loading. | Require nonzero glyphs and real metric checks. |
| [Exact head-field comparison](/tmp/woff2-independent-research.ylOCO2/head-field-comparison.json) | Equivalent content does not mean byte identity. | Empty DSIG and head flags/checksum differences. | Corrects overly broad earlier wording and Muse's checksum-only head description. |
| [Codex format/raster probe](/tmp/woff2-independent-research.ylOCO2/extended-probe-corrected.json), [fixture verification](/tmp/woff2-independent-research.ylOCO2/report-verification.json) | Existing source propagation works. | Actual CFF2 and variable outline changes; pickle/raster parity. | Closes the CFF2 research gap acknowledged by Muse. |
| [Codex dependency probe](/tmp/woff2-independent-research.ylOCO2/deptry-probe.json), [Muse lazy-import probe](/tmp/woff2-research-muse/evidence/12_deptry_core_lazy_import.json) | — | Both dependency approaches can pass deptry. | Choose on dependency ownership, not merely checker output. |
| [Provenance evidence](/tmp/woff2-independent-research.ylOCO2/provenance.json), [last-touch evidence](/tmp/woff2-research-muse/evidence/18_upstream_commit.json) | — | Pinned bytes/hash/license and distinct commit meanings. | Offline unchanged fixture. |
| [fonts.py](/Users/mepcotterell/devel/cs1302-pycodevis/src/pycodevis/fonts.py:374), [FontSource](/Users/mepcotterell/devel/cs1302-pycodevis/src/pycodevis/fonts.py:117), [pipeline.py](/Users/mepcotterell/devel/cs1302-pycodevis/src/pycodevis/pipeline.py:225), [raster.py](/Users/mepcotterell/devel/cs1302-pycodevis/src/pycodevis/raster.py:272) | Current loading/source/cache/rendering flow. | Existing behavior and test surface. | Localize production logic to fonts.py. |
| FontTools contributors. (2026). [WOFF2 implementation, v4.69.1](https://raw.githubusercontent.com/fonttools/fonttools/4.69.1/Lib/fontTools/ttLib/woff2.py), [package dependencies](https://raw.githubusercontent.com/fonttools/fonttools/4.69.1/setup.py), and [release notes](https://raw.githubusercontent.com/fonttools/fonttools/4.69.1/NEWS.rst). | Decoder and serialization behavior. | Fixed bounded-decompression implementation. | Upstream extra and minimum release. |
| World Wide Web Consortium. (2024). [WOFF File Format 2.0](https://www.w3.org/TR/WOFF2/). | Container conversion and reconstructed font data. | Advisory size; DSIG and lossless-transformation flag. | Avoid byte-equality assumptions and invalid size checks. |
| Recursive Project Authors. (2020). [OFL notice at verified commit](https://raw.githubusercontent.com/arrowtype/recursive/6d491202cea5cf6a493ef710cbef2527b9b08939/OFL.txt). | — | Distributed font license. | Preserve notice with vendored fixture. |
