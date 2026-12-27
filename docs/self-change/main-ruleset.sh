#!/usr/bin/env bash
# main を更新できるのを本人だけにする GitHub の設定（docs/self-change/RULESET.md）。本人が動かす。
#   main-ruleset.sh print               送る内容を出すだけ（何も変えない）
#   main-ruleset.sh show  <持ち主/名前>  今の設定を出す（何も変えない）
#   main-ruleset.sh on    <持ち主/名前>  2 つの ruleset を作る
#   main-ruleset.sh off   <持ち主/名前>  この 2 つだけを消す
# 必須にする CI の名前は CHECKS で変えられる（空白区切り）。
set -euo pipefail

CHECKS=${CHECKS:-inbox-api runner worker inbox-web inbox-e2e deploy-smoke previous-version}
OWNER_ONLY="main: only the owner updates"
CI_AND_PR="main: pull request and CI"

owner_only() { # 例外は「リポジトリの管理者」、PR のときだけ
  jq -n --arg name "$OWNER_ONLY" '{name: $name, target: "branch", enforcement: "active",
    bypass_actors: [{actor_type: "RepositoryRole", actor_id: 5, bypass_mode: "pull_request"}],
    conditions: {ref_name: {include: ["refs/heads/main"], exclude: []}},
    rules: [{type: "update"}]}'
}

ci_and_pr() { # 例外なし。15368 は GitHub Actions
  jq -n --arg name "$CI_AND_PR" --arg checks "$CHECKS" '{name: $name, target: "branch",
    enforcement: "active", bypass_actors: [],
    conditions: {ref_name: {include: ["refs/heads/main"], exclude: []}},
    rules: [{type: "deletion"}, {type: "non_fast_forward"},
      {type: "pull_request", parameters: {required_approving_review_count: 0,
        dismiss_stale_reviews_on_push: false, require_code_owner_review: false,
        require_last_push_approval: false, required_review_thread_resolution: false}},
      {type: "required_status_checks", parameters: {strict_required_status_checks_policy: false,
        required_status_checks: [$checks | splits("\\s+") | select(. != "")
          | {context: ., integration_id: 15368}]}}]}'
}

ours() { # 番号と名前
  gh api "repos/$1/rulesets?includes_parents=false" --jq '.[] | [.id, .name] | @tsv' |
    awk -F'\t' -v a="$OWNER_ONLY" -v b="$CI_AND_PR" '$2 == a || $2 == b'
}

repo() { [[ "${1:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo "持ち主/名前 を付けてください。"; exit 1; }; }

case ${1:-} in
print) owner_only; ci_and_pr ;;
show)
  repo "${2:-}"
  gh api "repos/$2/rulesets" --jq '.[].id' | while read -r id; do
    gh api "repos/$2/rulesets/$id" --jq '{name, enforcement, bypass_actors, rules: [.rules[].type]}'
  done
  ;;
on)
  repo "${2:-}"
  [ -z "$(ours "$2")" ] || { echo "もう入っています。変えるときは、先に off にしてください。"; exit 1; }
  read -r -p "$2 の main に入れます。よければ「入れる」と打ってください: " word
  [ "$word" = "入れる" ] || { echo "やめました。"; exit 1; }
  ci_and_pr | gh api -X POST "repos/$2/rulesets" --input - --jq '"入れました: \(.name)"'
  owner_only | gh api -X POST "repos/$2/rulesets" --input - --jq '"入れました: \(.name)"'
  ;;
off)
  repo "${2:-}"
  found=$(ours "$2")
  [ -n "$found" ] || { echo "入っていません。"; exit 0; }
  while IFS=$'\t' read -r id name; do
    gh api -X DELETE "repos/$2/rulesets/$id" && echo "消しました: $name"
  done <<<"$found"
  ;;
*) sed -n '2,7p' "$0"; exit 1 ;;
esac
