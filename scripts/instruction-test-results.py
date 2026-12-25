#!/usr/bin/env python3
"""Judge verbose instruction-test output for CI and local container checks.

unittest succeeds on skipped tests, so require complete verbose results,
a floor on the number of tests, and only the two native Windows checks
skipped on Linux. On failure, report each reason separately: how many
results were parsed, where parsing stopped, and which skips differ.
"""

from __future__ import annotations

import pathlib
import re
import sys

# Keep the current suite size as a floor so added tests can still pass,
# while an accidentally deleted test fails. Raise this in the same change
# that intentionally grows the suite.
MINIMUM_TESTS = 144

EXPECTED_SKIPS = {
    "InstructionTests.test_windows_junction": "'Windows junction check'",
    "DownloadsInstructionTests.test_windows_powershell_preflight_with_synthetic_registration":
        "'native Windows and explicit CHEZMOI_TEST_PWSH/CHEZMOI_TEST_BINARY are required'",
}

SUMMARY = re.compile(
    r"\n-+\nRan ([1-9]\d*) tests in \d+(?:\.\d+)?s\n\nOK(?: \(skipped=(\d+)\))?\n\Z"
)
ENTRY = re.compile(
    r"(\w+) \(__main__\.(\w+)\.\1\)(?:\n[^\n]+?)? \.\.\. (ok|skipped '[^'\n]*')\n"
)


def judge(log: str) -> list[str]:
    """Return the reasons the verbose log is incomplete or unexpected."""
    reasons: list[str] = []
    summary = SUMMARY.search(log)
    if not summary:
        reasons.append(
            "summary line not found: expected 'Ran <count> tests in <seconds>s' "
            "followed by 'OK' or 'OK (skipped=<count>)' at the end of the log"
        )
        return reasons

    reported = int(summary[1])
    reported_skips = int(summary[2]) if summary[2] is not None else 0
    if reported_skips != len(EXPECTED_SKIPS):
        reasons.append(
            f"summary reports skipped={reported_skips}, "
            f"expected skipped={len(EXPECTED_SKIPS)}"
        )
    seen: set[str] = set()
    skipped: dict[str, str] = {}
    position = 0
    duplicate = None
    while result := ENTRY.match(log, position):
        name = f"{result[2]}.{result[1]}"
        if name in seen:
            duplicate = name
            break
        seen.add(name)
        if result[3].startswith("skipped "):
            skipped[name] = result[3].removeprefix("skipped ")
        position = result.end()

    complete = duplicate is None and position == summary.start()
    if duplicate is not None:
        line = log.count("\n", 0, position) + 1
        reasons.append(f"duplicate test result for {duplicate} at line {line}")
    elif position != summary.start():
        line = log.count("\n", 0, position) + 1
        stopped = log[position:].split("\n", 1)[0]
        reasons.append(
            f"result parsing stopped at line {line} after {len(seen)} tests; "
            f"next line: {stopped!r}"
        )
    if len(seen) != reported:
        reasons.append(
            f"parsed {len(seen)} test results but the summary reports {reported} tests"
        )
    # The floor is about how many tests ran, which the summary reports even
    # when entry parsing stopped early; comparing the parsed count instead
    # would misreport a parse failure as a shrinking suite.
    if reported < MINIMUM_TESTS:
        reasons.append(
            f"only {reported} tests ran, below the floor of {MINIMUM_TESTS}; "
            "if tests were intentionally removed, lower MINIMUM_TESTS in "
            "scripts/instruction-test-results.py with the reason recorded"
        )
    # Skip excess/shortage can only be judged from a complete entry list;
    # a partial parse would blame skips that simply were not reached yet.
    if complete and skipped != EXPECTED_SKIPS:
        unexpected = sorted(set(skipped) - set(EXPECTED_SKIPS))
        missing = sorted(set(EXPECTED_SKIPS) - set(skipped))
        changed = sorted(
            name for name in set(skipped) & set(EXPECTED_SKIPS)
            if skipped[name] != EXPECTED_SKIPS[name]
        )
        if unexpected:
            reasons.append(f"unexpected skipped tests: {unexpected!r}")
        if missing:
            reasons.append(f"expected skipped tests did not skip: {missing!r}")
        if changed:
            reasons.append(f"skip reasons changed for: {changed!r}")
        reasons.append(f"observed skips: {skipped!r}")
    return reasons


def main() -> int:
    """Judge the verbose test log named on the command line.

    Returns 0 when the log is complete and expected, 1 with one line per
    failure reason on stderr otherwise, and 2 on a usage error.
    """
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <verbose-test-log>", file=sys.stderr)
        return 2
    log = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
    reasons = judge(log)
    if reasons:
        print("Incomplete or unexpected instruction test results:", file=sys.stderr)
        for reason in reasons:
            print(f"- {reason}", file=sys.stderr)
        return 1
    print(f"instruction test results OK: at least {MINIMUM_TESTS} tests, "
          "only the expected Windows skips")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
