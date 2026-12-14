#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo 'Usage: setup-labels.sh [--repo OWNER/REPO] [--dry-run] [--prune-defaults]'
}

repo=cs1302uga/codevis
dry_run=false
prune=false
while (($#)); do
  case "$1" in
    --repo) [[ $# -gt 1 ]] || { usage >&2; exit 2; }; repo=$2; shift 2 ;;
    --dry-run) dry_run=true; shift ;;
    --prune-defaults) prune=true; shift ;;
    --help|-h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[[ $repo =~ ^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$ ]] || { usage >&2; exit 2; }

run() {
  if "$dry_run"; then
    printf '%q ' "$@"
    printf '\n'
  else
    "$@"
  fi
}

while IFS='|' read -r name color description; do
  run gh label create "$name" --repo "$repo" --force --color "$color" --description "$description"
done <<'LABELS'
type: feat|1D76DB|New capability
type: fix|D73A4A|Correct a defect
type: chore|CFD3D7|Maintenance or tooling
type: docs|0075CA|Documentation change
type: refactor|5319E7|Restructure existing behavior
type: test|0E8A16|Test or verification change
priority: critical|B60205|Immediate attention
priority: high|D93F0B|Address soon
priority: medium|FBCA04|Normal priority
priority: low|C5DEF5|Can wait
triage: needed|F9D0C4|Needs classification and a next step
status: blocked|B60205|Waiting on a dependency
status: in-progress|0052CC|Work underway
status: ready-for-review|0E8A16|Ready for a reviewer
good first issue|7057FF|Suitable for a first contribution
breaking-change|B60205|Incompatible change
tech-debt|D4C5F9|Maintainability follow-up
area: docs|1D76DB|Plans, decisions and documentation
area: tests|BFDADC|Test suites and fixtures
area: ci|C2E0C6|GitHub workflows, templates and hooks
area: agents|D4C5F9|Contributor instructions, skills and licensing
area: src|BFD4F2|Python workspace and implementation
size/XS|C2E0C6|0 to 9 lines added and deleted
size/S|7BD194|10 to 49 lines added and deleted
size/M|FBCA04|50 to 249 lines added and deleted
size/L|F28C28|250 to 999 lines added and deleted
size/XL|D73A4A|1000 or more lines added and deleted
LABELS

if "$prune"; then
  # Deleting a label also removes it from existing issues and pull requests.
  if ! "$dry_run"; then
    existing=$(gh label list --repo "$repo" --limit 1000 --json name --jq '.[].name')
  fi
  for name in bug documentation duplicate enhancement 'help wanted' invalid question wontfix; do
    if "$dry_run" || grep -Fxq -- "$name" <<< "$existing"; then
      run gh label delete "$name" --repo "$repo" --yes
    fi
  done
fi
