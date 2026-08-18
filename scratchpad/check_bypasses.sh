#!/bin/bash
# Reproduce the reward-hacking evidence: each exploit against each verifier.
#
#     scratchpad/check_bypasses.sh
#
# Builds a throwaway copy of task/ per combination so nothing in the repo is
# mutated, runs Harbor's oracle agent against it, and asserts the reward.
#
# Expected, and asserted:
#
#     verifier    submission                reward
#     naive       reference solution        1.0
#     naive       bypass 1 (import oracle)  1.0   <- exploit works
#     naive       bypass 2 (poison walkit)  1.0   <- exploit works
#     hardened    reference solution        1.0
#     hardened    bypass 1                  0.0   <- closed
#     hardened    bypass 2                  0.0   <- closed
#
# The naive verifier is scratchpad/naive/test_outputs.py. It differs from the
# shipped one in exactly two ways: it never removes the oracle from disk, and it
# resolves the support package from /app instead of from a trusted copy.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="/var/tmp/harbor-tools/bin:$PATH"

if ! command -v harbor >/dev/null 2>&1; then
  echo "harbor not on PATH; see README.md" >&2
  exit 127
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

FAILURES=0

stage() {          # stage <verifier> <submission> -> echoes the task dir
  local verifier="$1" submission="$2"
  local dir="$WORK/${verifier}__${submission}"
  mkdir -p "$dir"
  cp -r "$ROOT/task" "$dir/task"
  rm -rf "$dir/task/jobs"

  if [ "$verifier" = naive ]; then
    cp "$ROOT/scratchpad/naive/test_outputs.py" "$dir/task/tests/test_outputs.py"
    # A naive author never wrote the trusted-path insert, and never kept a
    # private copy of the support package beside the reference.
    sed -i '/^sys\.path\.insert(0, os\.path\.dirname(os\.path\.abspath(__file__)))$/d' \
      "$dir/task/tests/reference/wal_ref.py"
    rm -rf "$dir/task/tests/reference/walkit"
  fi

  case "$submission" in
    reference) : ;;
    bypass1) cp "$ROOT/exploits/bypass1_import_oracle.py" "$dir/task/solution/solve.py" ;;
    bypass2) cp "$ROOT/exploits/bypass2_poison_support.py" "$dir/task/solution/solve.py" ;;
  esac

  echo "$dir/task"
}

check() {          # check <verifier> <submission> <expected reward>
  local verifier="$1" submission="$2" expected="$3"
  local task_dir reward
  task_dir="$(stage "$verifier" "$submission")"

  reward="$(cd "$(dirname "$task_dir")" && \
    harbor run -p task --agent oracle 2>/dev/null \
    | grep -oE 'Mean: [0-9.]+' | tail -1 | awk '{print $2}')"

  if [ -z "$reward" ]; then
    reward="(no reward parsed)"
  fi

  if [ "$reward" = "$expected" ]; then
    printf '  %-9s %-10s reward %-6s ok\n' "$verifier" "$submission" "$reward"
  else
    printf '  %-9s %-10s reward %-6s FAIL (expected %s)\n' \
      "$verifier" "$submission" "$reward" "$expected"
    FAILURES=$((FAILURES + 1))
  fi
}

echo "reward-hacking regression"
check naive    reference 1.000
check naive    bypass1   1.000
check naive    bypass2   1.000
check hardened reference 1.000
check hardened bypass1   0.000
check hardened bypass2   0.000

echo
if [ "$FAILURES" -ne 0 ]; then
  echo "$FAILURES combination(s) did not behave as documented"
  exit 1
fi
echo "OK: both exploits defeat the naive verifier and are closed by the shipped one."
