#!/usr/bin/env python3
"""Unit tests for scripts/instruction-test-results.py.

Run directly: python3 -B scripts/test-instruction-test-results.py
Also runs in the prek manual stage (instruction-test-results-tests hook),
so CI covers it too. Each case pins the failure reasons judge() reports
for one synthetic verbose unittest log.
"""

from __future__ import annotations

import importlib.util
import pathlib
import unittest

_SPEC = importlib.util.spec_from_file_location(
    "instruction_test_results",
    pathlib.Path(__file__).with_name("instruction-test-results.py"),
)
assert _SPEC is not None and _SPEC.loader is not None
results = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(results)

EXPECTED_SKIP_LINES = [
    "test_windows_junction (__main__.InstructionTests.test_windows_junction)"
    " ... skipped 'Windows junction check'",
    "test_windows_powershell_preflight_with_synthetic_registration"
    " (__main__.DownloadsInstructionTests"
    ".test_windows_powershell_preflight_with_synthetic_registration)"
    " ... skipped 'native Windows and explicit"
    " CHEZMOI_TEST_PWSH/CHEZMOI_TEST_BINARY are required'",
]
EXTRA_SKIP_LINE = (
    "test_extra (__main__.InstructionTests.test_extra) ... skipped 'surprise'"
)


def ok_lines(count: int) -> list[str]:
    """Return count synthetic verbose result lines, all passing."""
    return [
        f"test_case_{index:03d} (__main__.InstructionTests.test_case_{index:03d})"
        " ... ok"
        for index in range(count)
    ]


def make_log(lines: list[str], reported: int, skipped: int | None) -> str:
    """Join result lines and append a unittest summary with the given counts.

    A skipped value of None omits the "(skipped=N)" suffix, matching the
    summary unittest prints when nothing was skipped.
    """
    summary = f"\n------\nRan {reported} tests in 1.000s\n\nOK"
    if skipped is not None:
        summary += f" (skipped={skipped})"
    return "\n".join(lines) + "\n" + summary + "\n"


def normal_lines(total: int = 144) -> list[str]:
    """Return total result lines: passing tests plus the two expected skips."""
    return ok_lines(total - len(EXPECTED_SKIP_LINES)) + EXPECTED_SKIP_LINES


class JudgeTests(unittest.TestCase):
    def test_normal_log_has_no_reasons(self) -> None:
        """A complete log at the floor with the expected skips passes."""
        self.assertEqual(results.judge(make_log(normal_lines(), 144, 2)), [])

    def test_below_floor_reports_floor_only(self) -> None:
        """A suite below the floor reports only the floor reason."""
        reasons = results.judge(make_log(normal_lines(143), 143, 2))
        self.assertEqual(len(reasons), 1)
        self.assertIn("only 143 tests ran, below the floor of 144", reasons[0])

    def test_third_skip_names_the_unexpected_skip(self) -> None:
        """A third skip is named as unexpected alongside the count mismatch."""
        lines = normal_lines() + [EXTRA_SKIP_LINE]
        reasons = results.judge(make_log(lines, 145, 3))
        joined = "\n".join(reasons)
        self.assertIn("summary reports skipped=3, expected skipped=2", joined)
        self.assertIn("unexpected skipped tests: ['InstructionTests.test_extra']",
                      joined)
        self.assertIn("observed skips:", joined)

    def test_parse_stop_does_not_blame_floor_or_skips(self) -> None:
        """A parse stop reports the stop, not floor or skip conclusions."""
        lines = ok_lines(10) + ["this line is not a test result"]
        reasons = results.judge(make_log(lines, 144, 2))
        joined = "\n".join(reasons)
        self.assertIn("result parsing stopped at line 11 after 10 tests", joined)
        self.assertIn(
            "parsed 10 test results but the summary reports 144 tests", joined)
        self.assertNotIn("below the floor", joined)
        self.assertNotIn("did not skip", joined)
        self.assertNotIn("unexpected skipped", joined)
        self.assertNotIn("observed skips", joined)

    def test_missing_summary_is_reported(self) -> None:
        """A log without the summary line reports only that absence."""
        reasons = results.judge("\n".join(normal_lines()) + "\n")
        self.assertEqual(len(reasons), 1)
        self.assertIn("summary line not found", reasons[0])

    def test_zero_skips_reports_missing_expected_skips(self) -> None:
        """Zero skips reports the count mismatch and the missing expected skips."""
        reasons = results.judge(make_log(ok_lines(144), 144, None))
        joined = "\n".join(reasons)
        self.assertIn("summary reports skipped=0, expected skipped=2", joined)
        self.assertIn("expected skipped tests did not skip:", joined)
        self.assertIn("observed skips: {}", joined)


if __name__ == "__main__":
    unittest.main()
