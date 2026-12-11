# WOFF2 font input support

Status: approved and implemented; verification recorded in `walkthrough.md`.
Base: `ce929f2`. Research: December 10, 2026 (America/New_York).

## Objective

Accept single-face WOFF2 through the existing `FontMetricsEngine(font_path=...)`
and `FontMetricsEngine(font_bytes=...)` interface, alongside TTF/OTF. Preserve
existing measurement, layout, rendering, and serialized-source contracts.

This plan reconciles independent Codex GPT-6-Astra high and Muse Wonder Full
1.0 high reviews. Both performed isolated experiments; neither changed the
repository or its development environment. Their reports and command records
are linked in the source table. This directory keeps the WOFF2 proposal
separate from the completed deptry artifacts at the repository root.

## Verified findings

1. With Brotli installed, the current engine can parse WOFF2 through
   fontTools while HarfBuzz produces a zero-glyph face from the same compressed
   bytes. The positive UPEM check does not detect this. Fallback measurements
   can look plausible: Recursive Mono advances match by coincidence while
   ink bounds and baselines are wrong. Without Brotli, loading fails.
2. Both experiments fixed this by reconstructing SFNT (the underlying TTF/OTF
   font data) before passing bytes to either consumer. Existing scene/source
   propagation then supports raster rendering without another decoder.
3. The supplied Recursive WOFF2 is suitable. Its outlines, mappings, spacing,
   shaping tables, and variable-font data match the bundled font in the
   comparisons. Byte differences are expected conversion effects: omitted
   empty `DSIG`, changed `head.flags` (3 to 2051), and checksum adjustment.
   These are not evidence of a different font version. Equal font behavior
   does not imply equal bytes or hashes.
4. Default fontTools serialization updates timestamps. Disabling timestamp
   recalculation makes repeated conversion deterministic under the tested
   dependency versions. Cross-version byte identity is not guaranteed.
5. fontTools 4.69.0 introduced bounded WOFF decompression; 4.69.1 contains the
   same code with complete release provenance. The project already locks
   4.69.1 but permits older versions through its declared minimum.

## Recommended decisions

### One normalization point

Add one private helper in `fonts.py`, called after input bytes are selected
and before fontTools/HarfBuzz initialization. Detect WOFF2 by `wOF2` signature,
not filename suffix. Preserve existing SFNT bytes exactly, without saving or
rewriting them.

For WOFF2, reconstruct in memory with fontTools, retaining the underlying
TrueType or CFF/CFF2 flavor. Use `recalcTimestamp=False`,
`recalcBBoxes=False`, clear container flavor/flavor data, and use deterministic
table ordering. Do not instantiate variable fonts or preserve WOFF container
metadata/private blocks. Close temporary font objects on success and failure.

Use the resulting bytes consistently for metadata parsing, HarfBuzz,
`FontSource.data`, and its SHA-256. Preserve the bundled-font shortcut only
when the actual stored bytes match its pinned digest.

### Source identity and errors

Keep `FontSource` fields, equality, hash verification, and pickle format.
Its documented payload remains SFNT. WOFF2 callers enter through the engine;
do not silently normalize inside `FontSource.__post_init__` or add Muse's
proposed new signature restrictions there. This avoids an unnecessary public
constructor behavior change while protecting engine-produced sources.

Reject zero-glyph HarfBuzz faces in addition to invalid UPEM. Reject WOFF1 and
collections with clear `FontMetricsError` messages rather than allowing
fallback-only success. Wrap decoding and metadata-table failures consistently,
retain exception causes, and never substitute the bundled font on failure.

No new cache is needed. Serialized scenes carry normalized SFNT, so reloading
them does not require the original file or repeat decompression. A custom
source pickle is larger than the compressed file (about 2.38 MB versus 719 KB
for this fixture). Hashes identify stored bytes, not the original container or
a semantic font identity across fontTools releases.

### Dependencies: use the upstream extra

Change the core requirement to `fonttools[woff]>=4.69.1` and regenerate the
lockfile without unrelated upgrades. WOFF2 should work with a normal install,
including SVG-only usage. A project-level `woff2` extra is not recommended.

This chooses Codex's proposal over Muse's direct `brotli>=1.2.1` dependency
with an availability-only import. The upstream extra declares the decoder
relationship, selects Brotli bindings by interpreter, and passes deptry
without an ignore or an otherwise-unused import. Its explicit cost is the
additional `zopfli` package, used upstream for WOFF1 compression but unnecessary
for this feature. Installing it does not add WOFF1 support to pycodevis.

Retain upstream decompression limits and require the fixed dependency floor.
Do not duplicate the decoder or change its process-global limits. Its stream
bounds are not a guarantee of total process memory or CPU use. Do not compare
reconstructed size for exact equality with advisory `totalSfntSize`: the
supplied valid file itself has a different declared and reconstructed size.

### Offline reference fixture

Vendor the original, unmodified supplied WOFF2 under `tests/fixtures/fonts/`
with the OFL notice and a provenance README. Keep it out of the wheel. Tests
must not fetch GitHub or use installed system fonts.

- Original URL: <https://github.com/arrowtype/recursive/raw/refs/heads/main/fonts/ArrowType-Recursive-1.085/Recursive_Web/woff2_variable/Recursive_VF_1.085.woff2>
- Verified pinned retrieval commit: `6d491202cea5cf6a493ef710cbef2527b9b08939`.
- Last commit touching that path: `5f4be025122d72d4710267e959128e8986ebe435`.
- Size: 718,680 bytes.
- SHA-256: `145e9fc086d13403528384bdace7f2a4d5ecef72a2b10a749e99382dbecfce79`.

The two reported commit IDs identify different provenance facts, not
different downloaded fonts. Codex verified the pinned retrieval matches the
user's URL. Preserve the supplied font and license notices as distributed.

## Ordered implementation tasks

1. **Establish regression tests and dependencies.** Add the verified offline
   fixture, license/provenance, and focused failing WOFF2 tests. Update the
   fontTools requirement and lockfile. Acceptance: normal installation has
   decoding support; the tests expose the current zero-glyph/fallback failure.
2. **Implement normalization.** Change `fonts.py` at the existing input point,
   with deterministic conversion, SFNT passthrough, cleanup, and consistent
   errors. Acceptance: bytes/path loads produce real glyphs and matching
   metrics/outlines; existing TTF/OTF bytes and bundled identity are unchanged.
3. **Verify propagation and compatibility.** Extend font/raster tests for
   source hashes, cache reuse, source/scene pickle restoration, and rendering.
   Add compact synthetic static/variable TrueType and CFF/CFF2 coverage with
   meaningful variation effects. Acceptance: equivalent SFNT/WOFF2 inputs
   agree in metrics and glyph geometry; restored scenes render consistently.
4. **Document and run gates.** Update constructor/source docstrings and the
   README with a custom-font example using compatible typography. Run targeted
   tests, then formatting, Ruff, ty, deptry, and the complete pytest suite.
   Inspect package metadata and wheel contents. Record results and source
   citations in this directory's `walkthrough.md`; update `task.md`.

Tasks are sequential. Expected production edits are `fonts.py`,
`pyproject.toml`, `uv.lock`, and README. Additions to existing font/raster test
modules and small fixture helpers are justified by the matrix; no generic
font-testing framework is needed. Pipeline/renderers should need no changes.

## Acceptance details

- Exercise bytes, paths, and misleading extensions. Check proportional and
  monospace advances, ink bounds, baselines, glyph IDs, outlines, axes, and
  OpenType features. A PNG signature or monospace width alone is insufficient.
- Check repeat normalization with controlled clock changes rather than sleeps.
  Verify `sha256(data)` equals the stored digest, original SFNT data is
  untouched, and bundled-source pickle optimization remains intact.
- Verify source and scene pickle round trips, including a fresh process;
  restored-source cache reuse; and distinct fonts sharing a family name.
- Compare raster pixels or geometry against an SFNT control. Accessible SVG
  retains text, font styling, accessibility metadata, and measured textLength.
- Cover corrupt/truncated WOFF2, malformed metadata, zero-glyph faces,
  unsupported WOFF1/collections, missing decoder in an isolated process, and
  oversized declarations rejected before material expansion. Accept valid
  advisory-size discrepancies. Plain SFNT remains usable without a decoder.
- Validate normal package installation without requiring the raster extra;
  verify fixture/license packaging. Run all existing checks, including deptry.
- Research ran on macOS arm64/Python 3.14.6. Linux and Windows results remain
  unverified; record that limitation unless those environments are available.
  A new cross-platform CI system is not part of this change.

## Explicit scope limits

No CLI font flags, SVG font embedding, network font loading, WOFF1 support,
collection face selection, default-font replacement, font registry, fallback
system, or public resource-budget interface. Custom themes still need axes
compatible with their font. WOFF2 input support does not promise every color
or bitmap font technology, nor self-contained custom-font SVG display.

## Sources and reconciliation evidence

<!-- markdownlint-disable MD013 -->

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

Command-evidence records linked above contain arguments, stdin, stdout, stderr,
and exit status. Successful research prototypes are not an implemented feature
or a substitute for running the repository gates after approval.
