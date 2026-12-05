#!/usr/bin/env bash
set -eu

fail() { printf 'FAIL — %s\n' "$1" >&2; exit 1; }
project=$(cd -P -- "$(dirname -- "$0")/.." && pwd)
hook="$project/.githooks/pre-commit"
[[ -x $hook ]] || fail 'The pre-commit hook is missing or not executable.'
command -v gitleaks >/dev/null || fail 'Gitleaks is missing from PATH.'

# Isolate both commit attempts from the caller's repository and Git settings.
unset $(git rev-parse --local-env-vars)
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_COUNT=0
export GIT_AUTHOR_NAME='Hook test' GIT_AUTHOR_EMAIL='test@example.invalid'
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
git init -q --template= -b main "$work/repo"
cd -- "$work/repo"
mkdir -p -- .git/hooks
cp -p -- "$hook" .git/hooks/pre-commit

# Generate an offline test string. The staged and working copies deliberately differ.
write_probe() {
  printf 'gh%s_%s%s%s\n' p Q5vBm9L2nXr4 k7Ta1Wz8cMf3 y6Hp0Js5Nd2E > probe.txt
}
write_probe
git add -- probe.txt
printf 'clean fixture\n' > probe.txt
if git commit -qm 'Staged test credential' > "$work/blocked.log" 2>&1; then
  fail 'Git accepted the staged synthetic credential.'
fi
if ! grep -Eq 'RuleID:[[:space:]]+github-pat([[:space:]]|$)' "$work/blocked.log"; then
  cat "$work/blocked.log" >&2
  fail 'The rejection did not identify the expected Gitleaks rule.'
fi
if git rev-parse --verify --quiet HEAD >/dev/null; then
  fail 'The rejected first commit created a revision.'
fi

git add -- probe.txt
write_probe
if ! git commit -qm 'Clean staged fixture' > "$work/clean.log" 2>&1; then
  cat "$work/clean.log" >&2
  fail 'Git rejected the clean staged file.'
fi
printf 'clean fixture\n' > "$work/expected"
git show HEAD:probe.txt > "$work/committed"
cmp -- "$work/expected" "$work/committed" || fail 'Committed bytes differ from the staged clean file.'
printf '%s\n' 'Staged synthetic credential blocked. Clean staged file committed in the test repository.'
