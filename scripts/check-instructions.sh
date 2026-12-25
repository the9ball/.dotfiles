#!/bin/sh
# Run the instruction-document checks shared by CI and scripts/check-ci.ps1.
# Usage: sh scripts/check-instructions.sh [prerequisites|validate|test|all]
# The default (all) runs prerequisites, validation, and the test suite.
# Temporary files go to the system temporary directory, never the worktree,
# so the read-only container mount used by check-ci.ps1 works unchanged.
set -eu

mode=${1:-all}
case "$mode" in
    prerequisites|validate|test|all) ;;
    *)
        echo "usage: $0 [prerequisites|validate|test|all]" >&2
        exit 2
        ;;
esac

# Verify the environment the checks rely on: a Git worktree rooted at the
# current directory, the tracked validator/test files, an absolute executable
# CHEZMOI_TEST_BINARY, and working symlink creation in the system temp area.
check_prerequisites() {
    python3 --version
    test "$(git rev-parse --is-inside-work-tree)" = true
    test "$(git rev-parse --show-toplevel)" = "$PWD"
    git ls-files --error-unmatch -- \
        link-targets/agents/tools/validate-instructions.py \
        link-targets/agents/tools/test-instructions.py >/dev/null
    case "${CHEZMOI_TEST_BINARY:-}" in
        /*) ;;
        *)
            echo 'CHEZMOI_TEST_BINARY must be an absolute executable path.' >&2
            return 1
            ;;
    esac
    test -f "$CHEZMOI_TEST_BINARY"
    test -x "$CHEZMOI_TEST_BINARY"
    "$CHEZMOI_TEST_BINARY" --version
    # Prove symlink creation works without writing into the worktree,
    # which check-ci.ps1 mounts read-only.
    probe=$(mktemp -d)
    trap 'rm -f -- "$probe/link" "$probe/target"; rmdir -- "$probe"' EXIT
    printf '%s\n' instruction-ci > "$probe/target"
    ln -s target "$probe/link"
    test -L "$probe/link"
    cmp "$probe/target" "$probe/link"
    rm -f -- "$probe/link" "$probe/target"
    rmdir -- "$probe"
    trap - EXIT
}

# Check that instruction documents reference existing sources and targets.
run_validate() {
    python3 -B link-targets/agents/tools/validate-instructions.py
}

# Run the instruction test suite verbosely into a temp log, print the log,
# propagate a test failure as-is, and otherwise let
# scripts/instruction-test-results.py judge completeness and skips.
run_test() {
    output=$(mktemp)
    trap 'rm -f -- "$output"' EXIT
    status=0
    python3 -B link-targets/agents/tools/test-instructions.py -v >"$output" 2>&1 || status=$?
    cat "$output"
    if [ "$status" -ne 0 ]; then
        return "$status"
    fi
    python3 -B scripts/instruction-test-results.py "$output"
    rm -f -- "$output"
    trap - EXIT
}

case "$mode" in
    prerequisites) check_prerequisites ;;
    validate) run_validate ;;
    test)
        check_prerequisites
        run_test
        ;;
    all)
        check_prerequisites
        run_validate
        run_test
        ;;
esac
