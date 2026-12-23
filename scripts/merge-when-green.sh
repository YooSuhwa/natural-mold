#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || ! "$1" =~ ^[0-9]+$ ]]; then
  echo '사용법: bash scripts/merge-when-green.sh PR번호' >&2
  exit 1
fi
cd "$(dirname "${BASH_SOURCE[0]}")/.."

pull="$(gh pr view "$1" --json state,isDraft,baseRefName,headRefOid,url \
  --jq '[.state, .isDraft, .baseRefName, .headRefOid, .url] | @tsv')"
IFS=$'\t' read -r state draft base head url <<<"$pull"
if [[ "$state $draft $base" != 'OPEN false main' ]]; then
  echo '병합하지 않았습니다. main으로 합칠 열린 PR만 병합하고, 초안은 병합하지 않습니다.' >&2
  echo "  상태 $state, 초안 $draft, 합칠 브랜치 $base" >&2
  exit 1
fi

behind="$(gh api "repos/{owner}/{repo}/compare/main...$head" --jq .behind_by)"
if [[ "$behind" != 0 ]]; then
  echo "이 브랜치에는 main의 최근 커밋 ${behind}개가 없습니다. 확인은 계속합니다."
fi

required="$(python3 -c '
import json, sys
for rule in json.load(sys.stdin)["rules"]:
    if rule["type"] == "required_status_checks":
        for check in rule["parameters"]["required_status_checks"]:
            print(check["integration_id"], check["context"], sep="\t")
' <.github/rulesets/required-ci.json)"
reported="$(gh api --paginate \
  "repos/{owner}/{repo}/commits/$head/check-runs?filter=all&per_page=100" \
  --jq '.check_runs[] | [.app.id, .name, .id, .conclusion // .status, .html_url] | @tsv')"

blocking=''
while IFS= read -r check; do
  newest="$(awk -F'\t' -v check="$check" '
    $1 "\t" $2 == check && $3 + 0 > id { id = $3 + 0; shown = $4 "\t" $5 }
    END { print shown }' <<<"$reported")"
  IFS=$'\t' read -r outcome address <<<"$newest"
  if [[ "$outcome" != success ]]; then
    blocking+="  ${check#*$'\t'}: ${outcome:-결과 없음} ${address:-$url/checks}"$'\n'
  fi
done <<<"$required"

if [[ -n "$blocking" ]]; then
  echo '병합하지 않았습니다. 마지막 커밋에서 통과하지 않은 필수 체크가 있습니다.' >&2
  printf '%s' "$blocking" >&2
  exit 1
fi
echo "필수 체크가 모두 통과했습니다. PR #$1을 병합합니다."
gh pr merge "$1" --merge --match-head-commit "$head"
