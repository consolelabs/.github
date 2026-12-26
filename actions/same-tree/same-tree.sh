#!/usr/bin/env bash
# Did the pull request of this push already test exactly these files? Writes tested=true or
# tested=false to GITHUB_OUTPUT and one line why. Any doubt is false. Always ends with 0.
# The caller is action.yml; the README of the repo says how to use it.
# shellcheck disable=SC2015 # "a && b || no": no also has to run when b fails
# shellcheck disable=SC2016 # the $names in single quotes are jq variables
set -uo pipefail

finish() {
  echo "tested=$1" >> "$GITHUB_OUTPUT"
  echo "same-tree: tested=$1, $2"
  exit 0
}
no() { finish false "$1"; }

# GET <path under the repo> into $body. The token goes in over stdin, so no process list shows it.
get() {
  body=$(curl -fsS --max-time 20 -H @- -H 'Accept: application/vnd.github+json' \
    "${GITHUB_API_URL:-https://api.github.com}/repos/$GITHUB_REPOSITORY/$1" \
    <<< "Authorization: Bearer $TOKEN" 2> /dev/null) || no "cannot read $2"
  has_text || no "the answer for $2 is empty"
}
# jq 1.6 ends with 0 on empty input, so no empty text may reach pick.
has_text() { [[ $body == *[![:space:]]* ]]; }
# Reads one value or truth from $body. Fails on null, false, no output and on an odd answer.
pick() { jq -er "$@" <<< "$body" 2> /dev/null; }
is_sha() { [[ $1 =~ ^[0-9a-f]{40}$ && ! $1 =~ ^0+$ ]]; }

command -v curl > /dev/null && command -v jq > /dev/null || no "curl or jq is missing"
[ -n "${TOKEN:-}" ] || no "there is no token"
[[ ${WORKFLOW:-} =~ ^[A-Za-z0-9_-][A-Za-z0-9._-]*\.ya?ml$ ]] || no "the input workflow is not a file name"
jobs=$(sed 's/^[[:space:]]*//; s/[[:space:]]*$//; /^$/d' <<< "${JOBS:-}")
[ -n "$jobs" ] || no "the input jobs names no job"

# 1. A plain push to the default branch.
[ "${GITHUB_EVENT_NAME:-}" = push ] || no "this is not a push"
body=$(cat "${GITHUB_EVENT_PATH:-}" 2> /dev/null) && has_text || no "cannot read the event"
default=$(pick '.repository.default_branch | strings') || no "cannot read the event"
[ "${GITHUB_REF:-}" = "refs/heads/$default" ] || no "this is not the default branch"
pick --arg sha "$GITHUB_SHA" '.after == $sha and .forced == false' > /dev/null ||
  no "the event is a forced push or names another commit"
before=$(pick '.before | strings') && is_sha "$before" || no "the event names no commit before the push"

# 2. The one pull request that made this commit.
get "commits/$GITHUB_SHA/pulls?per_page=100" "the pull request of the commit"
pull=$(pick -c --arg sha "$GITHUB_SHA" --arg repo "$GITHUB_REPOSITORY" --arg base "$default" '
  [.[] | select(.merged_at != null and .merge_commit_sha == $sha
    and .base.ref == $base and .base.repo.full_name == $repo)]
  | select(length == 1) | .[0]') || no "no single merged pull request holds this commit"
body=$pull
number=$(pick '.number | numbers') && head=$(pick '.head.sha | strings') && is_sha "$head" &&
  branch=$(pick '.head.ref | strings') && head_repo=$(pick '.head.repo.full_name | strings') &&
  siblings=$(pick '"\(.head.repo.owner.login | strings):\(.head.ref)" | @uri') ||
  no "cannot read the head of the pull request"

# 3. The same files. The caller's workflow file is a part of the tree, so it is the same too.
get "git/commits/$GITHUB_SHA" "the pushed commit"
tree=$(pick '.tree.sha | strings') && is_sha "$tree" || no "cannot read the pushed tree"
get "git/commits/$head" "the head commit"
head_tree=$(pick '.tree.sha | strings') && is_sha "$head_tree" || no "cannot read the head tree"
[ "$tree" = "$head_tree" ] || no "the tree differs from the head of pull request $number"

# 4. A pull_request run tests the merge of the head into its base, not the head. Both have the
# same files only when the head holds all of the base. So: the head was up to date with the
# base, the base was never another branch, and no other pull request shares the head.
get "compare/$before...$head?per_page=1" "the distance to the base"
pick '.behind_by == 0' > /dev/null || no "the head was not up to date with its base"
get "issues/$number/events?per_page=100" "the history of the pull request"
pick 'type == "array" and length < 100
  and all(.[]; (.event | type) == "string" and (.event | test("base") | not))' > /dev/null ||
  no "the base of pull request $number changed, or its history is too long to tell"
get "pulls?state=all&head=$siblings&per_page=100" "the pull requests of the branch"
pick --arg sha "$head" --argjson number "$number" \
  'length < 100 and [.[] | select(.head.sha == $sha) | .number] == [$number]' > /dev/null ||
  no "another pull request may share the head"

# 5. The newest run of the workflow for that head, finished.
get "actions/workflows/$WORKFLOW/runs?event=pull_request&head_sha=$head&per_page=100" "the runs of $WORKFLOW"
run=$(pick -c '.workflow_runs | max_by(.run_number) | objects') || no "$WORKFLOW has no run for the pull request"
body=$run
pick --arg sha "$head" --arg branch "$branch" --arg repo "$head_repo" --arg path ".github/workflows/$WORKFLOW" '
  .event == "pull_request" and .head_sha == $sha and .head_branch == $branch
  and .head_repository.full_name == $repo and (.path | split("@")[0]) == $path' > /dev/null ||
  no "the newest run does not belong to the pull request"
pick '.status == "completed"' > /dev/null || no "the newest run is not finished"
id=$(pick '.id | numbers') && attempt=$(pick '.run_attempt | numbers') || no "cannot read the newest run"

# 6. A shared workflow at @main is not a part of the tree. Each run names the commit it used,
# so compare that run with this one.
refs='.referenced_workflows | arrays
  | select(all(.[]; [.path, .sha] | all(type == "string" and . != "")))
  | map([.path, .sha]) | sort'
ran=$(pick -c "$refs") || no "cannot read which shared workflow the pull request used"
get "actions/runs/${GITHUB_RUN_ID:-0}" "this run"
now=$(pick -c "$refs") || no "cannot read which shared workflow this run uses"
[ "$ran" = "$now" ] || no "the shared workflow changed since the pull request ran"

# 7. Each named job is there and green in the latest attempt.
get "actions/runs/$id/attempts/$attempt/jobs?per_page=100" "the jobs of the run"
pick '(.jobs | type) == "array" and .total_count == (.jobs | length)' > /dev/null || no "cannot read all jobs of the run"
while IFS= read -r job; do
  pick --arg job "$job" '[.jobs[] | select(.name == $job)]
    | length > 0 and all(.[]; .status == "completed" and .conclusion == "success")' > /dev/null ||
    no "the job \"$job\" did not end with success in the pull request"
done <<< "$jobs"

finish true "pull request $number tested the same tree in run $id"
