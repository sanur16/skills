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

from check_diff_coverage import check_diff_coverage
from check_proof import check_proof, main
from discover_repo import discover
from record_coverage_evidence import record_coverage_evidence


class ModeProofTests(unittest.TestCase):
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

    def test_branch_mode_requires_verified_head_and_rejects_stale_or_missing_proof(self) -> None:
        self.write("app.py", "def f(x):\n    return x\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write("app.py", "def f(x):\n    return x + 1\n")
        head_1 = self.commit("feat-1")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cov_report = tmp_dir / "cov.json"
            manifest_path = tmp_dir / "evidence.json"
            payload = json.dumps({
                "files": {"app.py": {"executed_lines": [1, 2], "missing_lines": []}},
            })
            record_coverage_evidence(
                self.root,
                [
                    sys.executable, "-c",
                    "from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.argv[2], encoding='utf-8')",
                    str(cov_report), payload,
                ],
                reports=[cov_report],
                output=manifest_path,
                base="main",
            )
            cov_data = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=manifest_path, require_evidence=True,
            )
            cov_json = tmp_dir / "cov_result.json"
            cov_json.write_text(json.dumps(cov_data), encoding="utf-8")

            # Valid branch proof passes via recorded evidence manifest or verified coverage JSON
            ok = check_proof(
                self.root, mode="branch", base="main", expected_head=head_1,
                coverage_json_path=cov_json, tests_passed=3,
            )
            self.assertTrue(ok["passed"], ok["failure_reasons"])
            ok_live = check_proof(
                self.root, mode="branch", base="main", expected_head=head_1,
                coverage_evidence_path=manifest_path, tests_passed=3,
            )
            self.assertTrue(ok_live["passed"], ok_live["failure_reasons"])

            # Deliberate failure 0: raw unverified report without evidence manifest fails branch proof
            fail_unverified = check_proof(
                self.root, mode="branch", base="main", expected_head=head_1,
                coverage_reports=[cov_report], tests_passed=3,
            )
            self.assertFalse(fail_unverified["passed"])
            self.assertTrue(any("evidence manifest" in r for r in fail_unverified["failure_reasons"]))
            self.assertTrue(any("verified_head" in r for r in fail_unverified["failure_reasons"]))

            # Deliberate failure 1: missing verified_head (e.g. diagnostic/relaxed run)
            no_vh = dict(cov_data, verified_head=None)
            no_vh_path = tmp_dir / "no_vh.json"
            no_vh_path.write_text(json.dumps(no_vh), encoding="utf-8")
            fail_vh = check_proof(
                self.root, mode="branch", base="main", expected_head=head_1,
                coverage_json_path=no_vh_path,
            )
            self.assertFalse(fail_vh["passed"])
            self.assertTrue(any("verified_head" in r for r in fail_vh["failure_reasons"]))

            # Deliberate failure 2: HEAD moved past reviewed commit / coverage verified_head
            self.write("app.py", "def f(x):\n    return x + 2\n")
            self.commit("feat-2")
            fail_stale = check_proof(
                self.root, mode="branch", base="main", expected_head=head_1,
                coverage_json_path=cov_json,
            )
            self.assertFalse(fail_stale["passed"])
            self.assertTrue(any("does not match expected reviewed commit" in r for r in fail_stale["failure_reasons"]))
            self.assertTrue(any("verified_head" in r for r in fail_stale["failure_reasons"]))

    def test_commit_mode_passes_without_verified_head_and_rejects_commit_mismatch_or_dirty_tree(self) -> None:
        self.write("app.py", "X = 1\n")
        c1 = self.commit("c1")
        self.write("app.py", "X = 2\n")
        c2 = self.commit("c2")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cov_report = tmp_dir / "cov.json"
            cov_report.write_text(json.dumps({
                "files": {"app.py": {"executed_lines": [1], "missing_lines": []}},
            }), encoding="utf-8")
            cov_data = check_diff_coverage(self.root, mode="commit", commit=c2, reports=[cov_report])
            # Confirm check_diff_coverage leaves verified_head=None in commit mode
            self.assertIsNone(cov_data["verified_head"])
            cov_json = tmp_dir / "cov.json.out"
            cov_json.write_text(json.dumps(cov_data), encoding="utf-8")
            disc_json = tmp_dir / "disc.json"
            disc_json.write_text(json.dumps(discover(self.root, "commit", commit=c2)), encoding="utf-8")

            # Valid commit mode succeeds WITHOUT verified_head
            ok = check_proof(
                self.root, mode="commit", commit=c2, expected_commit=c2,
                discovery_path=disc_json, coverage_json_path=cov_json,
            )
            self.assertTrue(ok["passed"], ok["failure_reasons"])

            # Deliberate failure: mismatched expected_commit
            fail_commit = check_proof(
                self.root, mode="commit", commit=c2, expected_commit=c1,
                coverage_json_path=cov_json,
            )
            self.assertFalse(fail_commit["passed"])
            self.assertTrue(any("does not match expected commit" in r for r in fail_commit["failure_reasons"]))

            # Deliberate failure: coverage proof was for a different commit
            wrong_cov = dict(cov_data, commit=c1)
            wrong_cov_path = tmp_dir / "wrong_cov.json"
            wrong_cov_path.write_text(json.dumps(wrong_cov), encoding="utf-8")
            fail_cov_commit = check_proof(
                self.root, mode="commit", commit=c2, coverage_json_path=wrong_cov_path,
            )
            self.assertFalse(fail_cov_commit["passed"])
            self.assertTrue(any("commit mode coverage commit" in r for r in fail_cov_commit["failure_reasons"]))

            # Deliberate failure: dirty working tree diverges from target commit
            self.write("app.py", "X = 999\n")
            fail_dirty = check_proof(self.root, mode="commit", commit=c2)
            self.assertFalse(fail_dirty["passed"])
            self.assertTrue(any("diverges from target commit" in r for r in fail_dirty["failure_reasons"]))

    def test_staged_mode_uses_index_fingerprint_and_rejects_drift_or_mixed_files(self) -> None:
        self.write("app.py", "X = 1\n")
        self.commit("base")
        self.write("app.py", "X = 2\n")
        self.git("add", "app.py")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            disc = discover(self.root, "staged")
            disc_json = tmp_dir / "disc.json"
            disc_json.write_text(json.dumps(disc), encoding="utf-8")
            cov_report = tmp_dir / "cov.json"
            cov_report.write_text(json.dumps({
                "files": {"app.py": {"executed_lines": [1], "missing_lines": []}},
            }), encoding="utf-8")
            cov_data = check_diff_coverage(self.root, mode="staged", reports=[cov_report])
            self.assertIsNone(cov_data["verified_head"])
            cov_json = tmp_dir / "cov_out.json"
            cov_json.write_text(json.dumps(cov_data), encoding="utf-8")

            # Valid staged mode passes WITHOUT verified_head
            ok = check_proof(
                self.root, mode="staged",
                expected_index_fingerprint=disc["index_fingerprint"],
                discovery_path=disc_json, coverage_json_path=cov_json,
            )
            self.assertTrue(ok["passed"], ok["failure_reasons"])

            # Deliberate failure: mixed staged + unstaged edit on same file
            self.write("app.py", "X = 3\n")
            fail_mixed = check_proof(
                self.root, mode="staged", expected_index_fingerprint=disc["index_fingerprint"],
            )
            self.assertFalse(fail_mixed["passed"])
            self.assertTrue(any("mixed staged and unstaged" in r for r in fail_mixed["failure_reasons"]))

            # Deliberate failure: staged index changed after discovery
            self.git("add", "app.py")
            fail_fp = check_proof(
                self.root, mode="staged",
                expected_index_fingerprint=disc["index_fingerprint"],
                discovery_path=disc_json,
            )
            self.assertFalse(fail_fp["passed"])
            self.assertTrue(any("index fingerprint" in r for r in fail_fp["failure_reasons"]))

    def test_local_mode_passes_without_verified_head_and_rejects_wrong_discovery_source(self) -> None:
        self.write("app.py", "X = 1\n")
        self.commit("base")
        self.write("app.py", "X = 2\n")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            disc = discover(self.root, "local")
            disc_json = tmp_dir / "disc.json"
            disc_json.write_text(json.dumps(disc), encoding="utf-8")
            cov_report = tmp_dir / "cov.json"
            cov_report.write_text(json.dumps({
                "files": {"app.py": {"executed_lines": [1], "missing_lines": []}},
            }), encoding="utf-8")

            ok = check_proof(
                self.root, mode="local", discovery_path=disc_json,
                coverage_reports=[cov_report], tests_passed=1,
            )
            self.assertTrue(ok["passed"], ok["failure_reasons"])
            self.assertIsNone(ok["coverage"]["verified_head"])

            # Deliberate failure: wrong evidence_source in local discovery
            bad_disc = dict(disc, evidence_source="index")
            bad_disc_path = tmp_dir / "bad_disc.json"
            bad_disc_path.write_text(json.dumps(bad_disc), encoding="utf-8")
            fail_src = check_proof(self.root, mode="local", discovery_path=bad_disc_path)
            self.assertFalse(fail_src["passed"])
            self.assertTrue(any("working-tree" in r for r in fail_src["failure_reasons"]))

    def test_cli_exit_codes(self) -> None:
        self.write("README.md", "hi\n")
        head = self.commit("base")
        self.git("switch", "-c", "feature")
        self.write("README.md", "hi 2\n")
        head = self.commit("feat")

        out = io.StringIO()
        with redirect_stdout(out):
            code = main([
                "--root", str(self.root), "--mode", "branch", "--base", "main",
                "--expected-head", head, "--tests-passed", "2", "--pretty",
            ])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out.getvalue())["passed"])

        # Exit 1 on deliberate failure (skipped test)
        out1 = io.StringIO()
        with redirect_stdout(out1):
            code1 = main([
                "--root", str(self.root), "--mode", "branch", "--base", "main",
                "--expected-head", head, "--tests-passed", "2", "--tests-skipped", "1",
            ])
        self.assertEqual(code1, 1)
        self.assertFalse(json.loads(out1.getvalue())["passed"])

        # Exit 2 on invalid input
        out2 = io.StringIO()
        with redirect_stdout(out2):
            code2 = main([
                "--root", str(self.root), "--mode", "branch", "--tests-passed", "-1",
            ])
        self.assertEqual(code2, 2)
        self.assertIn("error", json.loads(out2.getvalue()))

    def test_test_report_formats_relaxed_coverage_and_discovery_failures(self) -> None:
        self.write("app.py", "def f(x):\n    return x\n")
        self.commit("base")
        self.git("switch", "-c", "feature")
        self.write("app.py", "def f(x):\n    return x + 1\n")
        head = self.commit("feat")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # pytest-json-report passing & failing
            pytest_ok = tmp_dir / "pytest_ok.json"
            pytest_ok.write_text(json.dumps({"summary": {"passed": 4, "failed": 0, "skipped": 0, "total": 4}}), encoding="utf-8")
            # generic JSON with error
            generic_err = tmp_dir / "generic_err.json"
            generic_err.write_text(json.dumps({"passed": 2, "failed": 0, "errors": 1, "skipped": 0}), encoding="utf-8")
            # JUnit suite attributes only (no testcase children) with zero tests
            junit_zero = tmp_dir / "zero.xml"
            junit_zero.write_text('<testsuite tests="0" failures="0" errors="0" skipped="0"/>', encoding="utf-8")
            # Relaxed coverage JSON
            relaxed_cov = tmp_dir / "relaxed_cov.json"
            relaxed_cov.write_text(json.dumps({
                "mode": "branch",
                "passed": True,
                "evidence_verified": True,
                "verified_head": head,
                "thresholds": {"min_line": 80.0, "min_branch": 100.0},
                "excluded_by_arg": ["gen/*"],
                "coverage_exclusions": [{"file": "app.py", "line": 2, "pragma": "pragma-no-cover"}],
                "worktree_divergence": [],
            }), encoding="utf-8")
            # Failed discovery JSON
            bad_disc = tmp_dir / "bad_disc.json"
            bad_disc.write_text(json.dumps({
                "mode": "branch",
                "head": head,
                "preflight_ok": False,
                "secret_findings": [{"file": "app.py", "line": 1, "type": "aws-access-key"}],
                "diff_check": {"ok": False},
            }), encoding="utf-8")

            ok = check_proof(
                self.root, mode="branch", base="main", expected_head=head, test_json_paths=[pytest_ok],
            )
            self.assertTrue(ok["passed"], ok["failure_reasons"])

            fail_relaxed = check_proof(
                self.root, mode="branch", base="main", expected_head=head,
                coverage_json_path=relaxed_cov, test_json_paths=[generic_err],
            )
            self.assertFalse(fail_relaxed["passed"])
            self.assertTrue(any("relaxed below 100%" in r for r in fail_relaxed["failure_reasons"]))
            self.assertTrue(any("--exclude" in r for r in fail_relaxed["failure_reasons"]))
            self.assertTrue(any("coverage-ignore pragmas" in r for r in fail_relaxed["failure_reasons"]))
            self.assertTrue(any("test error" in r for r in fail_relaxed["failure_reasons"]))

            fail_zero = check_proof(
                self.root, mode="branch", base="main", expected_head=head,
                junit_paths=[junit_zero], discovery_path=bad_disc,
            )
            self.assertFalse(fail_zero["passed"])
            self.assertTrue(any("zero executed tests" in r for r in fail_zero["failure_reasons"]))
            self.assertTrue(any("preflight_ok" in r for r in fail_zero["failure_reasons"]))
            self.assertTrue(any("secret_findings" in r for r in fail_zero["failure_reasons"]))
            self.assertTrue(any("diff_check" in r for r in fail_zero["failure_reasons"]))


if __name__ == "__main__":
    unittest.main()
