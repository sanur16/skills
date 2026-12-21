#!/usr/bin/env python3

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_pr_proof import check_pr_proof, main


class PrProofTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "Test"], check=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(self, path: str, content: str) -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def commit(self, message: str = "fixture") -> str:
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qm", message], check=True)
        return self.git("rev-parse", "HEAD").strip()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, text=True,
            stdout=subprocess.PIPE,
        ).stdout

    def test_pr_proof_passes_and_fails_on_stale_commit_low_coverage_and_failed_or_skipped_tests(self) -> None:
        self.write("src/calc.py", "def add(a, b):\n    return a + b\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write(
            "src/calc.py",
            "def add(a, b):\n"
            "    if a < 0:\n"
            "        return 0\n"
            "    return a + b\n",
        )
        reviewed_sha = self.commit("feat")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            full_cov = tmp_dir / "full.json"
            full_cov.write_text(json.dumps({
                "files": {
                    "src/calc.py": {
                        "executed_lines": [1, 2, 3, 4],
                        "missing_lines": [],
                        "executed_branches": [[2, 3], [2, 4]],
                        "missing_branches": [],
                    },
                },
            }), encoding="utf-8")
            low_cov = tmp_dir / "low.json"
            low_cov.write_text(json.dumps({
                "files": {
                    "src/calc.py": {
                        "executed_lines": [1, 2, 4],
                        "missing_lines": [3],
                        "executed_branches": [[2, 4]],
                        "missing_branches": [[2, 3]],
                    },
                },
            }), encoding="utf-8")

            junit_ok = tmp_dir / "ok.xml"
            junit_ok.write_text(
                '<testsuite tests="2" failures="0" errors="0" skipped="0">'
                '<testcase name="t1"/><testcase name="t2"/>'
                "</testsuite>",
                encoding="utf-8",
            )
            junit_fail = tmp_dir / "fail.xml"
            junit_fail.write_text(
                '<testsuites><testsuite tests="2" failures="1" errors="0" skipped="0">'
                '<testcase name="t1"/><testcase name="t2"><failure message="boom"/></testcase>'
                "</testsuite></testsuites>",
                encoding="utf-8",
            )
            junit_skip = tmp_dir / "skip.xml"
            junit_skip.write_text(
                '<testsuite tests="2" failures="0" errors="0" skipped="1">'
                '<testcase name="t1"/><testcase name="t2"><skipped/></testcase>'
                "</testsuite>",
                encoding="utf-8",
            )
            vitest_pending = tmp_dir / "vitest.json"
            vitest_pending.write_text(json.dumps({
                "numTotalTests": 3, "numPassedTests": 2, "numFailedTests": 0,
                "numPendingTests": 1, "numTodoTests": 0,
            }), encoding="utf-8")

            # Happy path: exact reviewed HEAD + 100% diff coverage + 100% passing tests
            ok = check_pr_proof(
                self.root, base="main", expected_head=reviewed_sha,
                coverage_reports=[full_cov], require_coverage=True, junit_paths=[junit_ok],
            )
            self.assertTrue(ok["passed"], ok["failure_reasons"])
            self.assertEqual(ok["coverage"]["verified_head"], reviewed_sha)

            # Deliberate failure 1: missing --expected-head
            no_head = check_pr_proof(
                self.root, base="main", expected_head=None, junit_paths=[junit_ok],
            )
            self.assertFalse(no_head["passed"])
            self.assertTrue(any("--expected-head" in r for r in no_head["failure_reasons"]))

            # Deliberate failure 2: low coverage (< 100% line/branch)
            fail_cov = check_pr_proof(
                self.root, base="main", expected_head=reviewed_sha,
                coverage_reports=[low_cov], require_coverage=True, junit_paths=[junit_ok],
            )
            self.assertFalse(fail_cov["passed"])
            self.assertTrue(any("coverage:" in r for r in fail_cov["failure_reasons"]))

            # Deliberate failure 3: failed test in JUnit XML
            fail_test = check_pr_proof(
                self.root, base="main", expected_head=reviewed_sha,
                coverage_reports=[full_cov], require_coverage=True, junit_paths=[junit_fail],
            )
            self.assertFalse(fail_test["passed"])
            self.assertTrue(any("failed test" in r for r in fail_test["failure_reasons"]))

            # Deliberate failure 4: unexpected skipped test (JUnit XML and Vitest JSON)
            fail_skip_junit = check_pr_proof(
                self.root, base="main", expected_head=reviewed_sha,
                coverage_reports=[full_cov], require_coverage=True, junit_paths=[junit_skip],
            )
            self.assertFalse(fail_skip_junit["passed"])
            self.assertTrue(any("unexpected skipped test" in r for r in fail_skip_junit["failure_reasons"]))

            fail_skip_vitest = check_pr_proof(
                self.root, base="main", expected_head=reviewed_sha,
                coverage_reports=[full_cov], require_coverage=True, test_json_paths=[vitest_pending],
            )
            self.assertFalse(fail_skip_vitest["passed"])
            self.assertTrue(any("unexpected skipped test" in r for r in fail_skip_vitest["failure_reasons"]))

            # Deliberate failure 5: missing required test results and missing required coverage
            fail_missing = check_pr_proof(
                self.root, base="main", expected_head=reviewed_sha, require_coverage=True,
            )
            self.assertFalse(fail_missing["passed"])
            self.assertTrue(any("test proof is required" in r for r in fail_missing["failure_reasons"]))
            self.assertTrue(any("coverage proof is required" in r for r in fail_missing["failure_reasons"]))

            # Deliberate failure 6: stale commit (HEAD advanced after review)
            self.write("src/calc.py", "def add(a, b):\n    return a + b\n")
            self.commit("follow-up")
            fail_stale = check_pr_proof(
                self.root, base="main", expected_head=reviewed_sha, junit_paths=[junit_ok],
            )
            self.assertFalse(fail_stale["passed"])
            self.assertTrue(any("does not match expected reviewed commit" in r for r in fail_stale["failure_reasons"]))

            # CLI exit code check
            out = io.StringIO()
            with redirect_stdout(out):
                code = main([
                    "--root", str(self.root), "--base", "main",
                    "--expected-head", reviewed_sha, "--junit", str(junit_ok),
                ])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out.getvalue())["passed"])


if __name__ == "__main__":
    unittest.main()
