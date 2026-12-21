#!/usr/bin/env python3

from __future__ import annotations

import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_diff_coverage import (
    EVIDENCE_SCHEMA_VERSION,
    check_diff_coverage,
    file_fingerprint,
    main as check_main,
)
from record_coverage_evidence import (
    main as record_main,
    record_coverage_evidence,
)


def _write_report_command(report_path: Path, content: str) -> list[str]:
    return [
        sys.executable,
        "-c",
        (
            "import pathlib, sys; "
            "p = pathlib.Path(sys.argv[1]); "
            "p.parent.mkdir(parents=True, exist_ok=True); "
            "p.write_text(sys.argv[2], encoding='utf-8')"
        ),
        str(report_path),
        content,
    ]


class CoverageEvidenceTests(unittest.TestCase):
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

    def _lcov_full(self, rel_file: str = "src/math.ts") -> str:
        return "\n".join([
            f"SF:{(self.root / rel_file).resolve()}",
            "DA:1,1",
            "DA:2,1",
            "DA:3,1",
            "DA:5,1",
            "BRDA:2,0,0,1",
            "BRDA:2,0,1,1",
            "end_of_record",
            "",
        ])

    def _setup_feature_repo(self) -> str:
        self.write("src/math.ts", "export function f(x: number) {\n  return x;\n}\n")
        self.commit("base")
        self.git("switch", "-q", "-c", "feature")
        self.write(
            "src/math.ts",
            "export function f(x: number) {\n"
            "  if (x > 0) {\n"
            "    return x;\n"
            "  }\n"
            "  return -x;\n"
            "}\n",
        )
        return self.commit("feat")

    def test_record_and_verify_clean_branch_evidence_and_relaxed_option_guard(self) -> None:
        head = self._setup_feature_repo()
        with tempfile.TemporaryDirectory() as out_dir:
            report_path = Path(out_dir) / "lcov.info"
            manifest_path = Path(out_dir) / "evidence.json"
            cmd = _write_report_command(report_path, self._lcov_full())

            manifest = record_coverage_evidence(
                self.root, cmd, [report_path, report_path], manifest_path, base="main",
            )
            self.assertEqual(manifest["schema_version"], EVIDENCE_SCHEMA_VERSION)
            self.assertEqual(manifest["git_head"], head)
            self.assertFalse(manifest["git_dirty"])
            self.assertEqual(manifest["dirty_paths"], [])
            self.assertEqual(manifest["command"], cmd)
            self.assertEqual(manifest["changed_files"], ["src/math.ts"])
            self.assertEqual(manifest["tested_files"], ["src/math.ts"])
            self.assertEqual(len(manifest["reports"]), 1)
            _, expected_sha, expected_size = file_fingerprint(report_path)
            self.assertEqual(manifest["reports"][0]["sha256"], expected_sha)
            self.assertEqual(manifest["reports"][0]["size_bytes"], expected_size)

            # Auto-loads reports from manifest and certifies verified_head == HEAD
            res = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=manifest_path, require_evidence=True,
            )
            self.assertTrue(res["passed"])
            self.assertTrue(res["evidence_verified"])
            self.assertEqual(res["evidence_errors"], [])
            self.assertEqual(res["verified_head"], head)
            self.assertEqual(res["reports"][0]["sha256"], expected_sha)
            self.assertEqual(res["reports"][0]["size_bytes"], expected_size)

            # Passing matching explicit --report alongside --evidence also verifies cleanly
            res_explicit = check_diff_coverage(
                self.root, mode="branch", base="main", reports=[report_path],
                evidence=manifest_path, require_evidence=True,
            )
            self.assertTrue(res_explicit["passed"])
            self.assertTrue(res_explicit["evidence_verified"])
            self.assertEqual(res_explicit["verified_head"], head)

            # Relaxed thresholds or exclusions still refuse to populate verified_head
            for option in (
                {"allow_exclusions": True},
                {"min_line": 75.0},
                {"min_branch": 90.0},
                {"exclude_globs": ["src/*.ts"]},
            ):
                relaxed = check_diff_coverage(
                    self.root, mode="branch", base="main", evidence=manifest_path, **option,
                )
                self.assertIsNone(relaxed["verified_head"])

            # Commit mode verifies against the matching commit SHA
            res_commit = check_diff_coverage(
                self.root, mode="commit", commit=head, evidence=manifest_path, require_evidence=True,
            )
            self.assertTrue(res_commit["passed"])
            self.assertTrue(res_commit["evidence_verified"])
            self.assertIsNone(res_commit["verified_head"])

    def test_rejects_stale_earlier_commit_evidence_and_tampered_or_swapped_reports(self) -> None:
        commit_a = self._setup_feature_repo()
        with tempfile.TemporaryDirectory() as out_dir:
            report_path = Path(out_dir) / "lcov.info"
            manifest_a = Path(out_dir) / "evidence-a.json"
            record_coverage_evidence(
                self.root,
                _write_report_command(report_path, self._lcov_full()),
                [report_path],
                manifest_a,
                base="main",
            )

            # Make a new commit B without re-running coverage tests
            self.write(
                "src/math.ts",
                "export function f(x: number) {\n"
                "  if (x > 0) {\n"
                "    return x + 1;\n"
                "  }\n"
                "  return -x;\n"
                "}\n",
            )
            commit_b = self.commit("edit-without-rerunning-tests")
            self.assertNotEqual(commit_a, commit_b)

            # 1) Passing stale commit-A manifest on commit B must FAIL
            stale_manifest_res = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=manifest_a, require_evidence=True,
            )
            self.assertFalse(stale_manifest_res["passed"])
            self.assertFalse(stale_manifest_res["evidence_verified"])
            self.assertIsNone(stale_manifest_res["verified_head"])
            self.assertTrue(any("does not match checked branch commit" in err for err in stale_manifest_res["evidence_errors"]))

            # 2) Passing stale commit-A report without manifest cannot produce verified_head
            unverified_res = check_diff_coverage(
                self.root, mode="branch", base="main", reports=[report_path],
            )
            self.assertFalse(unverified_res["evidence_verified"])
            self.assertIsNone(unverified_res["verified_head"])

            # 3) Trying to record evidence without updating the pre-existing stale report must FAIL
            manifest_stale_attempt = Path(out_dir) / "stale-attempt.json"
            with self.assertRaisesRegex(RuntimeError, "not updated by the command"):
                record_coverage_evidence(
                    self.root,
                    [sys.executable, "-c", "pass"],
                    [report_path],
                    manifest_stale_attempt,
                    base="main",
                )
            self.assertFalse(manifest_stale_attempt.exists())

            # 4) Record fresh manifest on commit B, then tamper with report bytes -> SHA-256 mismatch FAILS
            manifest_b = Path(out_dir) / "evidence-b.json"
            record_coverage_evidence(
                self.root,
                _write_report_command(report_path, self._lcov_full()),
                [report_path],
                manifest_b,
                base="main",
            )
            # Tamper with the report after tests ran (even keeping valid LCOV syntax!)
            report_path.write_text(self._lcov_full() + "\n", encoding="utf-8")
            tampered_res = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=manifest_b, require_evidence=True,
            )
            self.assertFalse(tampered_res["passed"])
            self.assertFalse(tampered_res["evidence_verified"])
            self.assertIsNone(tampered_res["verified_head"])
            self.assertTrue(any("fingerprint mismatch" in err for err in tampered_res["evidence_errors"]))

            # Also fails cleanly (not exception) if report is truncated/corrupted after recording
            report_path.write_text("", encoding="utf-8")
            corrupted_res = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=manifest_b, require_evidence=True,
            )
            self.assertFalse(corrupted_res["passed"])
            self.assertFalse(corrupted_res["evidence_verified"])
            self.assertIsNone(corrupted_res["verified_head"])

            # 5) Swapping in a different report path not in the manifest -> path mismatch FAILS
            other_report = Path(out_dir) / "other.lcov"
            other_report.write_text(self._lcov_full(), encoding="utf-8")
            swapped_res = check_diff_coverage(
                self.root, mode="branch", base="main", reports=[other_report],
                evidence=manifest_b, require_evidence=True,
            )
            self.assertFalse(swapped_res["passed"])
            self.assertFalse(swapped_res["evidence_verified"])
            self.assertIsNone(swapped_res["verified_head"])
            self.assertTrue(any("not recorded in evidence manifest" in err for err in swapped_res["evidence_errors"]))

            # 6) Deleting recorded report after recording -> missing report FAILS cleanly
            report_path.unlink()
            deleted_res = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=manifest_b, require_evidence=True,
            )
            self.assertFalse(deleted_res["passed"])
            self.assertFalse(deleted_res["evidence_verified"])
            self.assertTrue(any("recorded coverage report is missing" in err for err in deleted_res["evidence_errors"]))

    def test_rejects_dirty_tree_failing_command_head_move_and_malformed_manifests(self) -> None:
        head = self._setup_feature_repo()
        with tempfile.TemporaryDirectory() as out_dir:
            report_path = self.root / "coverage" / "lcov.info"
            manifest_path = self.root / "coverage" / "evidence.json"

            # Uncommitted tracked edit fails recording by default
            self.write("src/math.ts", "export function f(x: number) { return x; }\n")
            with self.assertRaisesRegex(RuntimeError, "uncommitted changes"):
                record_coverage_evidence(
                    self.root,
                    _write_report_command(report_path, self._lcov_full()),
                    [report_path],
                    manifest_path,
                    base="main",
                )

            # With --allow-dirty, recorder truthfully records git_dirty=True, and checker rejects it
            dirty_manifest = record_coverage_evidence(
                self.root,
                _write_report_command(report_path, self._lcov_full()),
                [report_path],
                manifest_path,
                base="main",
                allow_dirty=True,
            )
            self.assertTrue(dirty_manifest["git_dirty"])
            self.assertIn("src/math.ts", dirty_manifest["dirty_paths"])
            dirty_res = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=manifest_path, require_evidence=True,
            )
            self.assertFalse(dirty_res["passed"])
            self.assertFalse(dirty_res["evidence_verified"])
            self.assertTrue(any("dirty working tree" in err for err in dirty_res["evidence_errors"]))

            # Restore clean worktree and remove in-repo untracked report/manifest before next checks
            self.git("checkout", "--", "src/math.ts")
            report_path.unlink()
            manifest_path.unlink()

            # Failing test command refuses to write manifest
            fail_manifest = Path(out_dir) / "fail.json"
            with self.assertRaisesRegex(RuntimeError, "exited with status 1"):
                record_coverage_evidence(
                    self.root,
                    [sys.executable, "-c", "import sys; sys.stderr.write('boom\\n'); sys.exit(1)"],
                    [Path(out_dir) / "never.lcov"],
                    fail_manifest,
                )
            self.assertFalse(fail_manifest.exists())

            # Test command that mutates repo files during execution fails clean recording
            dirty_cmd_report = Path(out_dir) / "post-dirty.lcov"
            dirty_cmd = [
                sys.executable, "-c",
                (
                    "import pathlib, sys; "
                    "pathlib.Path(sys.argv[1]).write_text('extra', encoding='utf-8'); "
                    "pathlib.Path(sys.argv[2]).write_text(sys.argv[3], encoding='utf-8')"
                ),
                str(self.root / "stray.txt"),
                str(dirty_cmd_report),
                self._lcov_full(),
            ]
            with self.assertRaisesRegex(RuntimeError, "left uncommitted working tree changes"):
                record_coverage_evidence(self.root, dirty_cmd, [dirty_cmd_report], Path(out_dir) / "m.json")
            (self.root / "stray.txt").unlink()

            # Transient __pycache__ / .coverage artifacts created during test run do not mark clean repo dirty
            transient_cmd = [
                sys.executable, "-c",
                (
                    "import pathlib, sys; "
                    "(pathlib.Path(sys.argv[1]) / '__pycache__').mkdir(exist_ok=True); "
                    "(pathlib.Path(sys.argv[1]) / '__pycache__' / 'm.pyc').write_bytes(b'x'); "
                    "(pathlib.Path(sys.argv[1]) / '.coverage').write_text('db', encoding='utf-8'); "
                    "pathlib.Path(sys.argv[2]).write_text(sys.argv[3], encoding='utf-8')"
                ),
                str(self.root),
                str(report_path),
                self._lcov_full(),
            ]
            clean_manifest = record_coverage_evidence(
                self.root, transient_cmd, [report_path], manifest_path, base="main",
            )
            self.assertFalse(clean_manifest["git_dirty"])
            self.assertEqual(clean_manifest["reports"][0]["path"], "coverage/lcov.info")
            clean_res = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=manifest_path, require_evidence=True,
            )
            self.assertTrue(clean_res["passed"])
            self.assertTrue(clean_res["evidence_verified"])
            self.assertEqual(clean_res["verified_head"], head)

            # Evidence manifest cannot be used for staged or local modes
            staged_res = check_diff_coverage(
                self.root, mode="staged", evidence=manifest_path,
            )
            self.assertFalse(staged_res["passed"])
            self.assertFalse(staged_res["evidence_verified"])
            self.assertTrue(any("not staged mode" in err for err in staged_res["evidence_errors"]))

            # Missing & malformed evidence manifests fail cleanly with evidence_errors
            missing_res = check_diff_coverage(
                self.root, mode="branch", base="main", evidence=Path(out_dir) / "missing.json",
            )
            self.assertFalse(missing_res["passed"])
            self.assertFalse(missing_res["evidence_verified"])
            self.assertTrue(any("could not be read" in err for err in missing_res["evidence_errors"]))

            bad_json = Path(out_dir) / "bad.json"
            bad_json.write_text("{not-json", encoding="utf-8")
            bad_json_res = check_diff_coverage(self.root, mode="branch", base="main", evidence=bad_json)
            self.assertFalse(bad_json_res["passed"])
            self.assertTrue(any("invalid JSON" in err for err in bad_json_res["evidence_errors"]))

            non_obj = Path(out_dir) / "list.json"
            non_obj.write_text("[]", encoding="utf-8")
            non_obj_res = check_diff_coverage(self.root, mode="branch", base="main", evidence=non_obj)
            self.assertFalse(non_obj_res["passed"])
            self.assertTrue(any("JSON object" in err for err in non_obj_res["evidence_errors"]))

            bad_fields = Path(out_dir) / "bad-fields.json"
            bad_fields.write_text(json.dumps({
                "schema_version": 99,
                "exit_code": 1,
                "command": [],
                "recorded_at": "",
                "root": "/tmp/not-this-repo",
                "git_dirty": "no",
                "git_head": "",
                "git_tree": "0" * 40,
                "reports": [
                    "not-a-dict",
                    {"path": "", "sha256": "abc", "size_bytes": 1},
                    {"path": "a.lcov", "sha256": "not-hex", "size_bytes": 1},
                    {"path": "b.lcov", "sha256": "a" * 64, "size_bytes": -1},
                    {"path": "c.lcov", "sha256": "a" * 64, "size_bytes": 1},
                    {"path": "c.lcov", "sha256": "b" * 64, "size_bytes": 1},
                ],
            }), encoding="utf-8")
            bad_fields_res = check_diff_coverage(self.root, mode="branch", base="main", evidence=bad_fields)
            self.assertFalse(bad_fields_res["passed"])
            self.assertFalse(bad_fields_res["evidence_verified"])
            self.assertGreaterEqual(len(bad_fields_res["evidence_errors"]), 8)

    def test_recorder_validates_inputs_missing_report_head_change_and_cli(self) -> None:
        head = self._setup_feature_repo()
        with tempfile.TemporaryDirectory() as out_dir:
            report_path = Path(out_dir) / "cov.lcov"
            manifest_path = Path(out_dir) / "manifest.json"

            with self.assertRaisesRegex(ValueError, "command"):
                record_coverage_evidence(self.root, [], [report_path], manifest_path)
            with self.assertRaisesRegex(ValueError, "--report"):
                record_coverage_evidence(self.root, [sys.executable, "-c", "pass"], [], manifest_path)
            with self.assertRaisesRegex(RuntimeError, "not created"):
                record_coverage_evidence(self.root, [sys.executable, "-c", "pass"], [report_path], manifest_path)

            # Command that moves HEAD mid-run must fail
            move_head_cmd = [
                sys.executable, "-c",
                (
                    "import pathlib, subprocess, sys; "
                    "subprocess.run(['git', '-C', sys.argv[1], 'commit', '--allow-empty', '-qm', 'moved'], check=True); "
                    "pathlib.Path(sys.argv[2]).write_text(sys.argv[3], encoding='utf-8')"
                ),
                str(self.root),
                str(report_path),
                self._lcov_full(),
            ]
            with self.assertRaisesRegex(RuntimeError, "HEAD changed"):
                record_coverage_evidence(self.root, move_head_cmd, [report_path], manifest_path)
            self.git("reset", "--hard", head)
            report_path.unlink()

            # CLI success + check_diff_coverage CLI with --evidence --require-evidence
            buf_rec = io.StringIO()
            with redirect_stdout(buf_rec):
                rec_code = record_main([
                    "--root", str(self.root),
                    "--base", "main",
                    "--report", str(report_path),
                    "--output", str(manifest_path),
                    "--pretty",
                    "--",
                    *_write_report_command(report_path, self._lcov_full()),
                ])
            self.assertEqual(rec_code, 0)
            self.assertEqual(json.loads(buf_rec.getvalue())["git_head"], head)

            buf_chk = io.StringIO()
            with redirect_stdout(buf_chk):
                chk_code = check_main([
                    "--root", str(self.root),
                    "--mode", "branch",
                    "--base", "main",
                    "--evidence", str(manifest_path),
                    "--require-evidence",
                    "--pretty",
                ])
            self.assertEqual(chk_code, 0)
            chk_payload = json.loads(buf_chk.getvalue())
            self.assertTrue(chk_payload["passed"])
            self.assertTrue(chk_payload["evidence_verified"])
            self.assertEqual(chk_payload["verified_head"], head)

            # CLI failure returns exit 1 with JSON payload
            buf_fail = io.StringIO()
            with redirect_stdout(buf_fail):
                fail_code = record_main([
                    "--root", str(self.root),
                    "--report", str(report_path),
                    "--output", str(Path(out_dir) / "nope.json"),
                ])
            self.assertEqual(fail_code, 1)
            self.assertFalse(json.loads(buf_fail.getvalue())["recorded"])

            # Exercise __main__ entrypoint
            script = Path(__file__).resolve().parent / "record_coverage_evidence.py"
            with patch.object(sys, "argv", [str(script), "--root", str(self.root), "--output", str(Path(out_dir) / "m2.json")]):
                with redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as cm:
                        runpy.run_path(str(script), run_name="__main__")
            self.assertEqual(cm.exception.code, 1)

    def test_non_executable_diff_passes_with_require_evidence_and_no_manifest(self) -> None:
        self.write("README.md", "# Docs\n")
        self.commit("base")
        self.git("switch", "-q", "-c", "docs")
        self.write("README.md", "# Updated Docs\n")
        head = self.commit("docs-only")

        res = check_diff_coverage(
            self.root, mode="branch", base="main", require_evidence=True,
        )
        self.assertFalse(res["applicable"])
        self.assertTrue(res["passed"])
        self.assertEqual(res["evidence_errors"], [])
        self.assertEqual(res["verified_head"], head)


if __name__ == "__main__":
    unittest.main()
