#!/usr/bin/env bash
set -euo pipefail

print_errors_of_each_step() {
  gh api --allow-escape-sequences "repos/{owner}/{repo}/actions/jobs/$1/logs" 2>/dev/null </dev/null |
    sed $'s/^[0-9-]*T[0-9:.]*Z //; s/\x1b\\[[0-9;]*m//g' |
    awk '
      function print_step(line) {
        for (line = 1; line <= last; line++)
          if (line > last - 60 || lines[line] ~ /^(##\[error\]| ?FAIL|ERROR )| - error: /) print lines[line]
        count = last = 0
      }
      /^##\[group\]Run / { print_step() }
      { lines[++count] = $0 }
      /^##\[error\]/ { last = count }
      END { print_step() }'
}

head="$(gh pr view "$@" --json headRefOid --jq .headRefOid)"
gh api --paginate "repos/{owner}/{repo}/commits/$head/check-runs?per_page=100" --jq '
  .check_runs[] | select(.app.slug == "github-actions") |
  select(.conclusion | IN("failure", "cancelled")) | "\(.id) \(.conclusion) \(.name)"' |
  while read -r job conclusion name; do
    echo "=== $name: $conclusion"
    if ! print_errors_of_each_step "$job" || [ "$conclusion" != failure ]; then
      gh api "repos/{owner}/{repo}/check-runs/$job/annotations" --jq '.[].message' </dev/null
    fi
  done
