# Register agent assets

Use [manage-attributions](../skills/manage-attributions/SKILL.md) before
installing, copying or adapting a skill, prompt, rule or script. Register
one file per row, including files bundled with a skill. Share a license
file between rows only if it covers each file.

- Use the asset's exact repository-relative path. For original work, use
  `First-party` as the source, `MIT` as the SPDX identifier and `LICENSE`
  as the path to the [project license](../../LICENSE).
- For imported work, record the upstream HTTPS URL followed by a space
  and the pinned tag or commit. Preserve the upstream author and SPDX
  expression. Record modifications or write `Unmodified`.
- Keep each upstream license verbatim in `.agents/licenses/<asset-name>.LICENSE`.
  Retain accompanying notices, copyright headers and any additional
  license texts. Use distinct filenames for different versions or terms.
  Keep older notices while covered files remain. Never replace upstream
  licensing with a project-wide default.
- If origin, terms or permission to redistribute remain unclear, leave the
  import out and flag the missing evidence. Never invent license metadata.

From the repository root, run
`uv run --no-project python .github/scripts/check_assets.py`.
It checks the file list and required fields. A reviewer checks authorship,
upstream version, permissions and whether the license bytes match.
Include the asset, registry changes and license files in the same commit.
