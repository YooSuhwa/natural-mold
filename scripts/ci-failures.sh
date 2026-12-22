#!/usr/bin/env bash
set -euo pipefail

head="$(gh pr view "$@" --json headRefOid --jq .headRefOid)"
gh api --paginate "repos/{owner}/{repo}/commits/$head/check-runs?per_page=100" --jq '
  .check_runs[] | select(.app.slug == "github-actions" and .conclusion == "failure") |
  "\(.id) \(.name)"' |
  while read -r job name; do
    echo "=== $name"
    gh api --allow-escape-sequences "repos/{owner}/{repo}/actions/jobs/$job/logs" </dev/null |
      sed $'s/^[^ ]* //; s/\x1b\\[[0-9;]*m//g' |
      awk '
        function print_step_up_to_its_last_error(line) {
          for (line = (last > 60 ? last - 60 : 1); line <= last; line++) print lines[line]
          count = last = 0
        }
        /^##\[group\]Run / { print_step_up_to_its_last_error() }
        { lines[++count] = $0 }
        /^##\[error\]/ { last = count }
        END { print_step_up_to_its_last_error() }'
  done
