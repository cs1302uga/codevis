# Font fixtures

`Recursive_VF_1.085.woff2` is the unmodified upstream Recursive variable font,
redistributed under the accompanying SIL Open Font License 1.1. Its embedded
copyright and license notices are retained. It is a test fixture, not the
application's bundled default font.

- Retrieved: December 10, 2026.
- Size: 718,680 bytes.
- SHA-256:
  `145e9fc086d13403528384bdace7f2a4d5ecef72a2b10a749e99382dbecfce79`.
- The accompanying license has SHA-256:
  `f9f539cf7549bd417159dbdb9c400943a5b60a7366c2c6fbde9f095173d82479`.
- [Original user-supplied URL](https://github.com/arrowtype/recursive/raw/refs/heads/main/fonts/ArrowType-Recursive-1.085/Recursive_Web/woff2_variable/Recursive_VF_1.085.woff2).
- [Verified pinned font](https://raw.githubusercontent.com/arrowtype/recursive/6d491202cea5cf6a493ef710cbef2527b9b08939/fonts/ArrowType-Recursive-1.085/Recursive_Web/woff2_variable/Recursive_VF_1.085.woff2).
- [License at the same commit](https://raw.githubusercontent.com/arrowtype/recursive/6d491202cea5cf6a493ef710cbef2527b9b08939/OFL.txt).
- Last commit modifying that font path:
  `5f4be025122d72d4710267e959128e8986ebe435`.

The glyph data and metrics match the bundled TTF in the tested comparisons.
Container conversion changes `DSIG`, `head.flags`, and checksum adjustment;
tests must not assume the two containers have identical bytes or hashes.
Tests use this local fixture without network access or system fonts.
