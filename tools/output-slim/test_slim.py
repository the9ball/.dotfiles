"""Unit tests for slim.py with synthetic data only.

Run from this directory:

    python3 -m unittest discover -s . -p "test_*.py"
"""
import subprocess
import sys
import unittest
from pathlib import Path

import slim

HERE = Path(__file__).resolve().parent
SLIM = HERE / "slim.py"


class DiffModeTest(unittest.TestCase):
    def test_hunk_body_lines_are_not_file_headers(self):
        # Regression (PR #604 review P2-1): lines inside a hunk that start
        # with --- / +++ are body lines, not file headers. a.txt gains
        # +3/-2 and there is no phantom.txt.
        diff = (
            "diff --git a/a.txt b/a.txt\n"
            "--- a/a.txt\n"
            "+++ b/a.txt\n"
            "@@ -1,3 +1,4 @@\n"
            " context\n"
            "--- old\n"
            "-ordinary\n"
            "+++ b/phantom.txt\n"
            "+++ new\n"
            "+ordinary\n"
        )
        body, ok = slim.mode_diff(diff)
        self.assertTrue(ok, body)
        self.assertIn("files_changed: 1", body)
        self.assertIn("| a.txt | 3 | 2 |", body)
        self.assertNotIn("phantom", body)

    def test_quoted_paths_with_spaces(self):
        diff = (
            'diff --git "a/sp ace.txt" "b/sp ace.txt"\n'
            '--- "a/sp ace.txt"\n'
            '+++ "b/sp ace.txt"\n'
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        )
        body, ok = slim.mode_diff(diff)
        self.assertTrue(ok, body)
        self.assertIn("files_changed: 1", body)
        self.assertIn("| sp ace.txt | 1 | 1 |", body)

    def test_unquote_octal_escapes(self):
        token = r'"b/\343\203\206\343\202\271\343\203\210.txt"'
        self.assertEqual(slim.unquote_git_path(token), "b/テスト.txt")

    def test_counts_match_numstat_for_multi_file(self):
        diff = (
            "diff --git a/x.py b/x.py\n"
            "--- a/x.py\n"
            "+++ b/x.py\n"
            "@@ -1,2 +1,3 @@\n"
            " keep\n"
            "-old\n"
            "+new1\n"
            "+new2\n"
            "diff --git a/y.py b/y.py\n"
            "--- a/y.py\n"
            "+++ b/y.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+line1\n"
            "+line2\n"
        )
        body, ok = slim.mode_diff(diff)
        self.assertTrue(ok, body)
        self.assertIn("| x.py | 2 | 1 |", body)
        self.assertIn("| y.py | 2 | 0 |", body)
        self.assertIn("| **total** | **4** | **1** |", body)

    def test_truncated_hunk_is_marked_incomplete(self):
        diff = (
            "diff --git a/a.txt b/a.txt\n"
            "--- a/a.txt\n"
            "+++ b/a.txt\n"
            "@@ -1,5 +1,5 @@\n"
            " only-one-line\n"
        )
        body, ok = slim.mode_diff(diff)
        self.assertFalse(ok)
        self.assertIn("incomplete", body)


class LogModeTest(unittest.TestCase):
    def test_consecutive_duplicates_compress_with_line_range(self):
        # Regression (PR #604 review P3-2): identical error lines must
        # still compress after line numbers are attached.
        text = "start\nerror boom\nerror boom\nerror boom\nend\n"
        body, ok = slim.mode_log(text)
        self.assertTrue(ok)
        self.assertIn("2-4: error boom", body)
        self.assertIn("x3", body)

    def test_exit_status_line_is_a_hit(self):
        # Regression (PR #604 review P3-1): a terminated process line is
        # a failure signal even with no error/fail keywords around.
        lines = ["neutral line"] * 30
        lines.append("process terminated: exit status 137")
        body, ok = slim.mode_log("\n".join(lines) + "\n")
        self.assertTrue(ok)
        self.assertIn("error/failure hits: 1", body)
        self.assertIn("exit status 137", body)


class JsonModeTest(unittest.TestCase):
    def test_invalid_json_is_unavailable(self):
        body, ok = slim.mode_json("{not json]\n")
        self.assertFalse(ok)
        self.assertIn("summary unavailable: invalid JSON", body)

    def test_valid_json_ok(self):
        body, ok = slim.mode_json('{"a": [1, 2, 3]}\n')
        self.assertTrue(ok)
        self.assertIn("top_level_keys (1): ['a']", body)

    def test_cli_exit_codes(self):
        proc = subprocess.run(
            [sys.executable, str(SLIM), "--mode", "json"],
            input="{broken", capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("summary unavailable", proc.stdout)
        proc = subprocess.run(
            [sys.executable, str(SLIM), "--mode", "json"],
            input='{"a": 1}', capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
