# Git and pull requests

Start with [AGENTS.md](../../AGENTS.md). Use GitHub Flow with one trunk,
`main`. Keep each change small enough to review and revert independently.

## Branches and issues

Use a short-lived branch for one issue. Use `feat/42-trace-reader` for
features, `fix/43-cursor-kind` for fixes and `chore/44-agent-rules` for
maintenance, tests or docs. Use a positive issue number and a lowercase
hyphenated slug. Rebase unpublished work on current main. Avoid merge
commits and never rewrite shared history without authorization.

Include `Closes #42` on its own line outside code blocks for issue 42. Match
the branch number. Link other issues separately. Squash after review and
use the PR title as the final subject. Inspect the final message before
merging. Only a release PR opened by `github-actions[bot]` from the
configured Release Please branch in this repository into `main` can skip
the branch and issue-link checks. Its messages still follow the policy.
Follow the [one-time import procedure](../../CONTRIBUTING.md#history-import)
at M1 to preserve historical messages and merge parents.

## Conventional Commits

Follow [Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/).
Use this form for every new commit. Use just the first line for a PR title.

```text
<type>[optional scope][optional !]: <description>

[optional body]

[optional footers]
```

- Use a lowercase type. Choose `feat` for functionality, `fix` for a defect,
  `chore` for maintenance, `docs` for documentation, `refactor` for internal
  changes, `ci` for automation, `build` for packaging, `perf` for performance,
  `test` for tests, `style` for formatting or `revert` to undo a change.
- Put an optional scope in parentheses. Prefer `core`, `tracer-java`,
  `renderer-memory-map`, `cli`, `agents`, `workflows`, `docs` or `tests`.
  Start with a lowercase letter or digit. Use lowercase letters, digits,
  dots, underscores, slashes and hyphens. Put the colon immediately after
  the type, scope or breaking mark. Use one space and a nonempty summary.
- Separate the body and footer block with blank lines. Explain the reason
  for the change and any migration steps. A footer has a token, a colon
  and space or a space and number sign, then a value. Hyphenate multiword
  tokens except `BREAKING CHANGE`. Values can continue on subsequent lines
  until the next footer. Use `Refs: #42` or `Refs #42` for related issues.
- Mark incompatibility with `!` immediately before the colon or a footer
  such as `BREAKING CHANGE: saved traces require conversion`. The uppercase
  token `BREAKING-CHANGE` is equivalent. Explain the break in the subject
  if omitting the footer. Put `!` in the PR title so squash preserves it.
  The specification treats other tokens without regard to case. Codevis
  requires lowercase types and scopes. Review body and footer semantics.
- Breaking changes imply a major release, features a minor release and
  fixes a patch. Other types have no inherent version bump. For a revert,
  identify the reverted commit and its reason in the body.

| Accepted | Rejected | Reason for rejection |
| --- | --- | --- |
| `feat(core): resolve aliases` | `core: aliases` | Unknown type |
| `fix(cli): preserve output` | `fix:missing space` | Missing space |
| `feat(core)!: replace reader` | `feat!(core): replace reader` | Wrong mark |
| `test: cover reuse` | `test:` | Empty description |

## Authorship and licensing

Never attach AI attribution or tool advertising to commits, PR descriptions,
titles, issue comments or source comments. This includes agent
`Co-Authored-By:` and `Signed-off-by:` lines, `Generated-by:`,
`Generated with` footers, badges and watermarks. Do not invent a human
sign-off or remove genuine author metadata. Keep legal notices intact.
The [asset registry](../licenses/ATTRIBUTIONS.md) records provenance.

Prek checks staged source comments and commit messages. CI also checks
the title, description and every commit unique to the PR. Review free-form
comments, footers and images manually. The automated checks recognize
common signatures. They cannot determine authorship.

## Labels

Use one primary type and priority. Replace triage with the current status.
The [setup script](../../.github/scripts/setup-labels.sh) owns label colors.

- Use `type: feat`, `type: fix`, `type: chore`, `type: docs`, `type: refactor`
  or `type: test`. Choose the closest type for other commit prefixes.
- Set `priority: critical`, `priority: high`, `priority: medium` or
  `priority: low` according to impact.
- Start issues with `triage: needed`. Use `status: blocked`,
  `status: in-progress` or `status: ready-for-review` as work changes.
- Add `good first issue`, `breaking-change` and `tech-debt` when applicable.
- Automation applies `area: docs`, `area: tests`, `area: ci`, `area: agents`
  and `area: src` by path. Added plus deleted lines determine one size.
  Use `size/XS` below 10, `size/S` for 10 to 49, `size/M` for 50 to 249,
  `size/L` for 250 to 999 and `size/XL` for at least 1000.
